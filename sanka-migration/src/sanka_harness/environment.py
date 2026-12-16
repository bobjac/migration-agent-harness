"""Trusted host-side Sanka operations. Never expose this object as an agent tool."""
from __future__ import annotations

import os
import subprocess
import tomllib
from collections import Counter
from pathlib import Path, PurePosixPath

from .contracts import Pilot, RunPolicy, Task, digest_files, require, sha

HASH_SCRIPT = 'from pathlib import Path; from sanka_bench.hashing import digest_tree; import sys; print(digest_tree(Path(sys.argv[1])))'


class SankaEnvironment:
    def __init__(self, root, pilot: Pilot, policy: RunPolicy, *, windows=None, distro='Ubuntu'):
        self.root = str(root)
        self.pilot, self.policy = pilot, policy
        self.windows = os.name == 'nt' if windows is None else windows
        self.wsl = ['wsl.exe', '--distribution', distro, '--exec']

    @classmethod
    def discover(cls, pilot, policy):
        root = os.environ.get('SANKA_BENCH_ROOT')
        distro = os.environ.get('SANKA_WSL_DISTRO', 'Ubuntu')
        if not root and os.name == 'nt':
            p = subprocess.run(['wsl.exe', '--distribution', distro, '--exec', 'wslpath', '-a',
                                str(Path.home() / 'agent-labs/sanka-bench')], capture_output=True,
                               check=True, timeout=policy.command_seconds)
            root = p.stdout.decode('utf-8').strip()
        elif not root:
            choices = [p for p in Path('/mnt/c/Users').glob('*/agent-labs/sanka-bench')
                       if (p / 'pyproject.toml').is_file() and (p / '.git').exists()]
            require(len(choices) == 1, 'Set SANKA_BENCH_ROOT to the working absolute Sanka checkout path')
            root = str(choices[0])
        require(root and root.startswith('/'), 'SANKA_BENCH_ROOT must be an absolute Linux/WSL path')
        return cls(root, pilot, policy, distro=distro)

    def run(self, *args, input_bytes=None, check=True, timeout=None):
        args = list(map(str, args))
        if self.windows:
            argv = self.wsl + ['bash', '-lc', 'cd -- "$1" || exit; shift; exec "$@"',
                               'sanka-harness', self.root, *args]
            kwargs = {}
        else:
            argv, kwargs = args, {'cwd': self.root}
        p = subprocess.run(argv, input=input_bytes, capture_output=True,
                           timeout=timeout or self.policy.command_seconds, **kwargs)
        if check and p.returncode:
            raise subprocess.CalledProcessError(p.returncode, argv, output=p.stdout, stderr=p.stderr)
        return p

    def text(self, *args, **kwargs):
        return self.run(*args, **kwargs).stdout.decode('utf-8')

    def uv(self, *args, **kwargs):
        return self.run('env', 'UV_LINK_MODE=copy', 'uv', *args, **kwargs)

    def verify(self):
        """Same pinned content checks as NB17–19. Report exact feed patch, never change it."""
        commit = self.text('git', 'rev-parse', 'HEAD').strip()
        require(commit == self.pilot.upstream_commit, 'Sanka revision differs from pilot')
        origin = self.text('git', 'remote', 'get-url', 'origin').strip().lower()
        require('sankahq/bench' in origin, 'Unexpected Sanka origin')
        changed = set(self.text('git', 'diff', '--name-only', 'HEAD').splitlines())
        require(changed <= {'pyproject.toml', 'uv.lock'},
                'Unexpected tracked Sanka changes; inspect git diff (see WSL file-mode troubleshooting)')
        extra = self.text('git', 'ls-files', '--others', '--exclude-standard').splitlines()
        require(not any(p.startswith(('tasks/', 'baselines/', 'src/')) for p in extra), 'Unexpected evaluator inputs')
        original = tomllib.loads(self.text('git', 'show', 'HEAD:uv.lock'))
        if self.windows:
            lock = self.run("cat", "uv.lock").stdout
        else:
            lock = (Path(self.root) / "uv.lock").read_bytes()
        current = tomllib.loads(lock.decode('utf-8'))
        pairs = lambda data: Counter((p['name'], p['version']) for p in data['package'])
        require(pairs(original) == pairs(current), 'Locked package versions changed')
        patch = self.run('git', 'diff', 'HEAD', '--', 'pyproject.toml', 'uv.lock').stdout
        return {'upstream_commit': commit, 'lock_digest': sha(lock), 'patch_digest': sha(patch)}, patch

    def check_docker(self):
        require(self.text('docker', 'info', '--format', '{{.OSType}}').strip() == 'linux', 'Docker must use Linux containers')
        return self.text('docker', 'version')

    def source(self, task: Task, *, allow_heldout=False):
        require(self.pilot.task(task.task_id, allow_heldout=allow_heldout) == task, 'Task identity mismatch')
        prefix = task.path + '/source'
        raw = self.run('git', 'ls-tree', '-r', '-z', self.pilot.upstream_commit, '--', prefix).stdout
        files = {}
        for entry in raw.split(b'\0'):
            if not entry:
                continue
            meta, full = entry.decode('utf-8').split('\t', 1)
            mode, kind, _ = meta.split()
            require(mode in ('100644', '100755') and kind == 'blob', 'Non-regular source entry')
            require(full.startswith(prefix + '/'), 'Source escaped prefix')
            rel = full[len(prefix)+1:]
            parts = PurePosixPath(rel).parts
            require(parts and all(p not in ('.', '..') and not p.startswith('.') and '\\' not in p and ':' not in p for p in parts), 'Unsafe source name')
            require(rel not in files and rel.casefold() not in {p.casefold() for p in files}, 'Source path collision')
            files[rel] = self.run('git', 'show', f'{self.pilot.upstream_commit}:{full}').stdout
        require(0 < len(files) <= 100, 'Source size outside pilot file bound')
        require(digest_files(files) == task.source_digest, 'Source bytes differ from frozen pilot')
        return files

    def digest(self, path):
        return self.uv('run', '--frozen', 'python', '-c', HASH_SCRIPT, path,
                       timeout=self.policy.hash_seconds).stdout.decode('utf-8').strip()

    def image(self):
        tag = 'sanka-bench:' + self.digest('.').removeprefix('sha256:')[:16]
        p = self.run('docker', 'image', 'inspect', tag, '--format', '{{.Id}}', check=False)
        return {'tag': tag, 'image_id': p.stdout.decode('utf-8').strip() if p.returncode == 0 else None}
