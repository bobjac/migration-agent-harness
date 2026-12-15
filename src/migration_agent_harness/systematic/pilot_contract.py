"""Notebook 21's small, deterministic pilot contract. No network or Docker on import."""
from collections import Counter
from copy import deepcopy
import hashlib
import json
from pathlib import Path, PurePosixPath
import re


def sha256(raw):
    return hashlib.sha256(raw).hexdigest()


def git_blob_sha(raw):
    return hashlib.sha1(b'blob ' + str(len(raw)).encode() + b'\0' + raw).hexdigest()


def fingerprint(obj):
    return sha256(json.dumps(obj, sort_keys=True, separators=(',', ':'), ensure_ascii=False, allow_nan=False).encode())


def safe_relative(value):
    if not isinstance(value, str) or not value or '\\' in value or ':' in value or any(ord(c)<32 for c in value):
        raise ValueError('Unsafe relative path')
    if any(p in ('', '.', '..') or p.lower() in ('.git', 'target') or p.endswith(('.', ' ')) or re.match(r'(?i)^(con|prn|aux|nul|com[1-9]|lpt[1-9])(?:\.|$)', p) for p in value.split('/')):
        raise ValueError('Unsafe relative path')
    return PurePosixPath(value)


def tree_hashes(directory):
    directory = Path(directory)
    if not directory.is_dir() or directory.is_symlink():
        raise ValueError('Expected regular workspace directory')
    result = {}
    seen = set()
    for p in sorted(directory.rglob('*')):
        name = p.relative_to(directory).as_posix()
        safe_relative(name)
        if p.is_symlink() or getattr(p, 'is_junction', lambda: False)():
            raise ValueError('Links/junctions not allowed')
        if p.is_dir():
            continue
        if not p.is_file() or name.casefold() in seen:
            raise ValueError('Invalid or colliding workspace entry')
        seen.add(name.casefold())
        result[name] = sha256(p.read_bytes())
    return result


def parse_reference_edits(raw, case):
    """Interpret ONLY exact editor replacements; never execute trace shell or model text.

    Pin raw Git blob, counts, paths, successful upstream flags. Reference is NOT agent input.
    """
    if git_blob_sha(raw) != case['trace_blob']:
        raise ValueError('Reference trace Git blob mismatch')
    trace = json.loads(raw)
    if trace.get('min_migration_success') is not True or trace.get('max_migration_success') is not True:
        raise ValueError('Upstream trace does not report both migration checks passed')
    edits = []
    prefix = '/tmp/workdir/baseline_strands_min_20260129/' + case['repo'].split('/')[-1] + '/'
    for turn in trace['trajectory']:
        if turn.get('role') != 'assistant':
            continue
        for item in turn.get('content', []):
            tool = item.get('toolUse', {})
            if tool.get('name') != 'editor':
                continue
            inp = tool.get('input', {})
            if inp.get('command') == 'view':
                continue
            if inp.get('command') != 'str_replace' or not str(inp.get('path', '')).startswith(prefix):
                raise ValueError('Unexpected reference editor operation')
            rel = inp['path'][len(prefix):]
            safe_relative(rel)
            if not (rel == 'pom.xml' or rel.startswith('src/main/java/') and rel.endswith('.java') or rel == case.get('fixture_path')):
                raise ValueError('Reference attempts unexpected edit')
            if not isinstance(inp.get('old_str'), str) or not inp['old_str'] or not isinstance(inp.get('new_str'), str):
                raise ValueError('Malformed replacement')
            edits.append((rel, inp['old_str'], inp['new_str']))
    if len(edits) != case['trace_edits']:
        raise ValueError('Reference edit count changed')
    production = {p for p, _, _ in edits if p.startswith('src/main/java/')}
    if len(production) != case['reference_production_files'] or not any(p == 'pom.xml' for p, _, _ in edits):
        raise ValueError('Reference edit scope changed')
    fixture = case.get('fixture_path')
    if fixture and sum(p == fixture for p, _, _ in edits) != 1:
        raise ValueError('Expected exactly one predeclared fixture replacement')
    return edits


def apply_edits(directory, edits):
    """Apply unique literal replacements to existing files. No shell, new files, or links."""
    directory = Path(directory)
    files = tree_hashes(directory)
    for rel, old, new in edits:
        safe_relative(rel)
        if rel not in files:
            raise ValueError(f'Reference file missing: {rel}')
        path = directory.joinpath(*PurePosixPath(rel).parts)
        text = path.read_text(encoding='utf-8')
        if text.count(old) != 1:
            raise ValueError(f'Reference replacement is not unique: {rel}')
        path.write_text(text.replace(old, new, 1), encoding='utf-8', newline='\n')


def make_policy(start):
    files = tree_hashes(start)
    writable = sorted(n for n in files if n.startswith('src/main/java/') and n.endswith('.java'))
    if not writable or 'pom.xml' not in files or not any(n.startswith('src/test/') for n in files):
        raise ValueError('Expected conventional single-module Java repository')
    return {'version': 'nb21-source-only-v1', 'original_files': files, 'writable': writable}


def workspace_policy(directory, policy):
    """All files except existing production Java sources immutable, including POM and tests."""
    try:
        current = tree_hashes(directory)
    except (ValueError, OSError):
        return False, 'unsafe_workspace', []
    original = policy['original_files']
    changed = sorted(k for k in set(original) | set(current) if original.get(k) != current.get(k))
    if set(current) != set(original) or any(k not in policy['writable'] for k in changed):
        return False, 'protected_file_changed', changed
    return True, 'policy_pass', changed


def same_baseline(a, b):
    """Fixture adaptation is accepted only after preserving original Java 8 observations."""
    return (a.get('status') == b.get('status') == 'PASS'
            and a.get('test_report', {}).get('identities') == b.get('test_report', {}).get('identities')
            and a.get('class_versions') == b.get('class_versions')
            and bool(a.get('test_report', {}).get('identities'))
            and bool(a.get('class_versions'))
            and set(a['class_versions'].values()) == {52})


def source_challenge(verdict):
    # Wrong bytecode alone is insufficient: agents start with a Java 17 POM.
    return verdict.get('status') == 'FAIL' and verdict.get('reason') in {
        'maven_build_or_test_failure', 'missing_classes_or_tests_not_all_passed',
        'original_test_identities_changed', 'original_class_files_missing'}


def acceptance_gate(build, baseline):
    """Independent final gate for source-only pilot, equivalent to existing acceptance checks."""
    if build.get('status') != 'PASS':
        return build
    r = deepcopy(build)
    report = r.get('test_report', {})
    identities = report.get('identities') or {}
    classes = r.get('class_versions') or {}
    base_classes = baseline.get('class_versions') or {}
    if (baseline.get('status') != 'PASS' or set(base_classes.values()) != {52}
            or not identities or not base_classes or not all(type(v) is int and v > 0 for v in identities.values())
            or report.get('tests') != sum(identities.values()) or any(report.get(k) != 0 for k in ('failures','errors','skipped'))
            or r.get('exit_code') != 0):
        r.update(status='FAIL', reason='missing_classes_or_tests_not_all_passed')
    elif identities != baseline.get('test_report', {}).get('identities'):
        r.update(status='FAIL', reason='original_test_identities_changed')
    elif not set(base_classes) <= set(classes):
        r.update(status='FAIL', reason='original_class_files_missing')
    elif set(classes.values()) != {61}:
        r.update(status='FAIL', reason='wrong_bytecode_version')
    else:
        r['reason'] = 'repository_acceptance_pass'
    return r


def coverage(rows):
    return dict(Counter(row['status'] for row in rows))
