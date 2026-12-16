"""Source-only workspace and the bounded tools proven in NB17–19.

Application-level guard, NOT an OS sandbox. Never give a native shell access to
this host workspace; NB21 will need a separately isolated runtime.
"""
from __future__ import annotations

import ast
import threading
import time
from pathlib import Path, PurePosixPath

from .contracts import TARGET_NAME, RunPolicy, digest_files, require, sha, utc_now

FORBIDDEN_IMPORTS = ('rest_framework', 'django.core.asgi', 'django.core.wsgi',
                     'django.core.handlers', 'django.test')


def unsafe_link(path):
    return path.is_symlink() or (hasattr(path, 'is_junction') and path.is_junction())


def safe_relative(name):
    p = PurePosixPath(name)
    require(not p.is_absolute() and str(p) == name and bool(p.parts) and
            all(part not in ('.', '..') and not part.startswith('.') and '\\' not in part and ':' not in part
                for part in p.parts), 'Unsafe relative filename')
    return p.parts


def regular_files(root):
    """Audit a tree without following links or reading generated code as modules."""
    root = Path(root)
    require(root.is_dir() and not unsafe_link(root), 'Unsafe workspace root')
    base = root.resolve()
    found = {}
    # Explicit traversal: do not descend into symlinks or Windows junctions.
    pending = [root]
    folded = set()
    while pending:
        parent = pending.pop()
        for p in parent.iterdir():
            name = p.relative_to(root).as_posix()
            safe_relative(name)
            require(not unsafe_link(p) and p.resolve().is_relative_to(base), 'Unsafe workspace entry')
            require(name.casefold() not in folded, 'Case-insensitive path collision')
            folded.add(name.casefold())
            if p.is_dir():
                pending.append(p)
            else:
                require(p.is_file(), 'Non-regular workspace entry')
                found[name] = p
    return found


class GenerationBudget:
    def __init__(self, seconds):
        self.started = time.monotonic()
        self.deadline = self.started + seconds

    def remaining(self):
        return max(0.0, self.deadline - time.monotonic())

    def expired(self):
        return self.remaining() <= 0


def create_workspace(root, source, source_digest):
    root = Path(root)
    require(digest_files(source) == source_digest, 'Source integrity mismatch')
    names = set()
    root.mkdir(parents=True, exist_ok=False)
    for name, data in source.items():
        parts = safe_relative(name)
        require(name.casefold() not in names, 'Source filename collision')
        names.add(name.casefold())
        path = root.joinpath(*parts)
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open('xb') as f:
            f.write(data)
    return root


def audit_workspace(root, source, policy: RunPolicy):
    """Admit only unchanged originals plus bounded target_*.py files.

    This also serves as a handoff audit for future isolated native coding tools.
    It assumes the trusted orchestrator has stopped all writers before auditing.
    """
    actual = regular_files(root)
    require(set(source) <= set(actual), 'Original source file missing')
    for name, expected in source.items():
        require(actual[name].stat().st_size == len(expected) and actual[name].read_bytes() == expected,
                'Original source was changed')
    names = sorted(set(actual) - set(source))
    require(len(names) <= policy.max_target_files, 'Too many generated files')
    require(all(TARGET_NAME.fullmatch(name) for name in names), 'Unexpected output filename')
    total = 0
    overlay = {}
    for name in names:
        size = actual[name].stat().st_size
        total += size
        require(size <= policy.max_file_bytes and total <= policy.max_total_bytes, 'Output size limit exceeded')
        data = actual[name].read_bytes()
        require(len(data) == size, 'Output changed during audit')
        data.decode('utf-8')
        overlay[name] = data
    return overlay


def static_diagnostics(overlay):
    issues = []
    if 'target_app.py' not in overlay:
        issues.append('Missing target_app.py; it must export app.')
    for name, data in sorted(overlay.items()):
        try:
            tree = ast.parse(data.decode('utf-8'), filename=name)
        except (SyntaxError, ValueError, UnicodeError) as exc:
            issues.append(f'{name}: syntax error at line {getattr(exc, "lineno", "?")}')
            continue
        for node in ast.walk(tree):
            modules = ([a.name for a in node.names] if isinstance(node, ast.Import)
                       else [node.module or ''] if isinstance(node, ast.ImportFrom) else [])
            for mod in modules:
                if any(mod == prefix or mod.startswith(prefix + '.') for prefix in FORBIDDEN_IMPORTS):
                    issues.append(f'{name}:{node.lineno}: forbidden serving import {mod}')
    return issues[:30]


class RepositoryTools:
    def __init__(self, root, source, policy, *, budget=None, emit=None):
        self.root = Path(root).resolve()
        self.source = dict(source)
        self.policy = policy
        self.budget = budget
        self.emit = emit
        self.written = set()
        self.log = []
        self.sealed = False
        self._lock = threading.RLock()

    def _path(self, name):
        require(name in self.source or name in self.written or TARGET_NAME.fullmatch(name), 'File not allowlisted')
        p = self.root
        for part in safe_relative(name):
            p = p / part
            require(not unsafe_link(p), 'Link is not permitted')
        require(p.resolve().is_relative_to(self.root), 'Path escapes workspace')
        return p

    def _list(self):
        return '\n'.join(f'{name} ({"source, read-only" if name in self.source else "target, editable"})'
                         for name in sorted(set(self.source) | self.written))

    def _read(self, path):
        require(path in self.source or path in self.written, 'File not allowlisted')
        p = self._path(path)
        require(p.is_file() and p.stat().st_size <= self.policy.max_file_bytes, 'Read size limit exceeded or missing file')
        return p.read_bytes().decode('utf-8')

    def _write(self, path, content):
        require(path not in self.source and TARGET_NAME.fullmatch(path), 'Only root-level target_*.py modules are writable')
        data = content.encode('utf-8')
        require(len(data) <= self.policy.max_file_bytes, 'File size limit exceeded')
        names = self.written | {path}
        require(len(names) <= self.policy.max_target_files, 'File count limit exceeded')
        total = len(data) + sum(self._path(n).stat().st_size for n in self.written if n != path)
        require(total <= self.policy.max_total_bytes, 'Total file size limit exceeded')
        self._path(path).write_bytes(data)
        self.written.add(path)
        return f'Wrote {path} ({len(data)} bytes).'

    def _check(self):
        issues = static_diagnostics({n: self._path(n).read_bytes() for n in self.written})
        return ('STATIC DIAGNOSTICS (not acceptance):\n' + '\n'.join(issues) if issues else
                'STATIC CHECKS OK: syntax and simple import hints only; no runtime or parity verified.')

    def call(self, operation, path=None, content=None):
        with self._lock:
            t = time.perf_counter()
            # Log only bounded metadata; a malicious tool argument may contain secrets.
            log_path = path if isinstance(path, str) and (path in self.source or TARGET_NAME.fullmatch(path)) else None
            op = operation if operation in ('list', 'read', 'write', 'check') else 'unknown'
            entry = {'attempt': len(self.log)+1, 'operation': op, 'path': log_path, 'utc': utc_now()}
            self.log.append(entry)
            try:
                require(not self.sealed, 'Workspace sealed')
                require(len(self.log) <= self.policy.tool_attempts, 'Tool budget exhausted')
                require(self.budget is None or not self.budget.expired(), 'Generation deadline reached')
                if op == 'list': result = self._list()
                elif op == 'read': result = self._read(path)
                elif op == 'write': result = self._write(path, content)
                elif op == 'check': result = self._check()
                else: raise ValueError('Unknown operation')
                entry.update(status='OK', output_chars=len(result))
                if op == 'write':
                    data = content.encode('utf-8')
                    entry.update(bytes=len(data), digest=sha(data))
                return result
            except (ValueError, TypeError, OSError, UnicodeError) as exc:
                reason = str(exc) if type(exc) is ValueError else 'File operation rejected'
                entry.update(status='DENIED', reason=reason)
                return 'DENIED: ' + reason
            finally:
                entry['seconds'] = round(time.perf_counter()-t, 6)
                if self.emit:
                    self.emit('tool.attempt', **entry)

    def seal(self):
        with self._lock:
            self.sealed = True

    def freeze(self):
        self.seal()
        overlay = audit_workspace(self.root, self.source, self.policy)
        require(set(overlay) == self.written, 'Untracked writer modified workspace')
        return overlay
