"""Task-specific acceptance and permission contract, from the reviewed notebook 17/19.
No previous-notebook execution. These rules are not a generic Maven sandbox.
"""
import hashlib
import io
import re
import struct
import subprocess
import zipfile
import xml.etree.ElementTree as ET
from collections import Counter
from pathlib import Path, PurePosixPath

NS = {'m': 'http://maven.apache.org/POM/4.0.0'}
COMPILER_VERSION = '3.11.0'
SUREFIRE_VERSION = '3.2.5'
JERSEY_VERSION = '2.35'
GUAVA_VERSION = '32.1.3-jre'
APPROVED_JERSEY_VERSIONS = {'2.25', JERSEY_VERSION}
APPROVED_NEW_DEPENDENCIES = {
    ('org.glassfish.jersey.inject', 'jersey-hk2'): JERSEY_VERSION,
    ('com.google.guava', 'guava'): GUAVA_VERSION,
}
NATIVE_TOOLS = ['view', 'grep', 'glob', 'edit']


def is_link(path):
    return path.is_symlink() or (hasattr(path, 'is_junction') and path.is_junction())


def file_hashes(directory):
    directory = Path(directory)
    if is_link(directory):
        raise ValueError('Workspace root is a link')
    result = {}
    for p in sorted(directory.rglob('*')):
        if is_link(p):
            raise ValueError('Link/junction not allowed')
        if p.is_file():
            result[p.relative_to(directory).as_posix()] = hashlib.sha256(p.read_bytes()).hexdigest()
    return result


def restore_zip(raw, destination, *, expected_sha256=None):
    """Extract a bounded, regular-file snapshot into a fresh directory.

    Reject paths that alias on Windows, alternate streams, links, traversal,
    duplicate entries and oversized contents before writing any bytes.
    """
    destination = Path(destination)
    if destination.exists() or destination.is_symlink():
        raise ValueError('Destination must not exist')
    if expected_sha256 and hashlib.sha256(raw).hexdigest() != expected_sha256:
        raise ValueError('Snapshot SHA256 mismatch')
    if len(raw) > 5_000_000:
        raise ValueError('Archive too large')
    reserved = {'CON','PRN','AUX','NUL',*(f'COM{i}' for i in range(1,10)),*(f'LPT{i}' for i in range(1,10))}
    seen, files = set(), []
    total = 0
    with zipfile.ZipFile(io.BytesIO(raw)) as z:
        for item in z.infolist():
            name = item.filename.rstrip('/')
            parts = name.split('/')
            if not name or any(not x or x in ('.','..') or x[-1] in (' ','.') or x.split('.')[0].upper() in reserved or any(c in x for c in '\\:<>"|?*') or any(ord(c)<32 for c in x) for x in parts):
                raise ValueError('Unsafe archive path')
            if any(x.lower() in ('.git','target') for x in parts):
                raise ValueError('Generated or Git file in snapshot')
            folded = name.casefold()
            mode = (item.external_attr >> 16) & 0o170000
            if folded in seen or mode not in (0,0o040000,0o100000):
                raise ValueError('Duplicate or nonregular archive entry')
            seen.add(folded)
            if len(seen)>500:
                raise ValueError('Too many archive entries')
            if item.is_dir():
                continue
            total += item.file_size
            if total > 5_000_000:
                raise ValueError('Expanded archive too large')
            files.append((parts,z.read(item)))
        if not files:
            raise ValueError('Empty archive')
    destination.mkdir(parents=True)
    try:
        for parts,data in files:
            target=destination.joinpath(*parts)
            target.parent.mkdir(parents=True,exist_ok=True)
            with target.open('xb') as stream:
                stream.write(data)
    except BaseException:
        import shutil
        shutil.rmtree(destination)
        raise
    return file_hashes(destination)


def export_source(source_cache, commit, destination):
    raw = subprocess.run(['git', '-C', str(source_cache), 'archive', '--format=zip', commit],
                         capture_output=True, check=True, timeout=120).stdout
    return restore_zip(raw, destination)


def tag(name):
    return '{' + NS['m'] + '}' + name


def plugins(tree):
    node = tree.find('m:build/m:plugins', NS)
    if node is None:
        raise ValueError('No build plugins element')
    return node


def artifact(plugin):
    return plugin.findtext('m:artifactId', namespaces=NS)


def plugin_named(tree, name):
    found = [p for p in plugins(tree) if artifact(p) == name]
    if len(found) != 1:
        raise ValueError(f'Expected one {name}')
    return found[0]


def xml_shape(node):
    return (node.tag, tuple(sorted(node.attrib.items())), (node.text or '').strip(),
            tuple(xml_shape(c) for c in node))


def compiler_pom_policy(text, original_pom):
    """Task-specific policy; not a generic Maven security validator."""
    try:
        tree = ET.fromstring(text)
        p = plugin_named(tree, 'maven-compiler-plugin')
        if p.tag != tag('plugin') or sum(x.tag==tag('configuration') for x in p)!=1:
            return False
        if any(x.tag not in {tag(k) for k in ('artifactId','groupId','version','inherited','configuration')} for x in p):
            return False
        fields = {x.tag.split('}')[-1]: (x.text or '').strip() for x in p if x.tag != tag('configuration')}
        if len(fields) != len(p) - 1 or set(fields) - {'artifactId','groupId','version','inherited'}:
            return False
        if fields.get('version') not in {'3.3', COMPILER_VERSION} or fields.get('groupId','org.apache.maven.plugins') != 'org.apache.maven.plugins' or fields.get('inherited','true') != 'true':
            return False
        conf = p.find('m:configuration', NS)
        if conf is None or conf.attrib or any(len(x) or x.attrib for x in conf):
            return False
        options = {x.tag.split('}')[-1]: (x.text or '').strip() for x in conf}
        if len(options) != len(conf) or options.get('encoding','utf-8').lower() != 'utf-8':
            return False
        if any(x.tag not in {tag(k) for k in ('encoding','source','target','release')} for x in conf):
            return False
        if set(options) - {'encoding','source','target','release'}:
            return False
        versions = {options[k] for k in ('source','target','release') if k in options}
        if not versions or not versions <= {'1.8','8','17'}:
            return False
        if p.attrib or any(x.attrib or len(x) for x in p if x.tag != tag('configuration')):
            return False
        plugins(tree).remove(p)
        extras = [x for x in plugins(tree) if artifact(x) == 'maven-surefire-plugin']
        if len(extras) > 1:
            return False
        if extras:
            s = extras[0]
            if s.tag != tag('plugin') or any(x.tag not in {tag(k) for k in ('groupId','artifactId','version')} for x in s):
                return False
            sf = {x.tag.split('}')[-1]: (x.text or '').strip() for x in s}
            if s.attrib or any(x.attrib or len(x) for x in s) or len(sf)!=len(s):
                return False
            if set(sf) - {'groupId','artifactId','version'} or sf.get('version') != SUREFIRE_VERSION or sf.get('groupId','org.apache.maven.plugins') != 'org.apache.maven.plugins':
                return False
            plugins(tree).remove(s)
        expected = ET.fromstring(original_pom)
        plugins(expected).remove(plugin_named(expected,'maven-compiler-plugin'))
        return xml_shape(tree) == xml_shape(expected)
    except (ET.ParseError, ValueError, AttributeError):
        return False


def pom_policy(text, original_pom):
    """Normalize only explicitly approved changes, then apply the original policy."""
    try:
        if re.search(r'<!\s*(?:DOCTYPE|ENTITY)\b', text, flags=re.I):
            return False
        tree=ET.fromstring(text)
        if any((node.tail or '').strip() for node in tree.iter()):
            return False
        managed=tree.find('m:dependencyManagement/m:dependencies', NS)
        jersey=[d for d in managed if d.findtext('m:groupId', namespaces=NS)=='org.glassfish.jersey.core'
                and d.findtext('m:artifactId', namespaces=NS)=='jersey-common']
        if len(jersey)!=1:
            return False
        v=jersey[0].find('m:version', NS)
        if v is None or v.text not in APPROVED_JERSEY_VERSIONS:
            return False
        v.text='2.25'
        deps=tree.find('m:dependencies', NS)
        seen=set()
        for d in list(deps):
            key=(d.findtext('m:groupId', namespaces=NS),d.findtext('m:artifactId', namespaces=NS))
            if key not in APPROVED_NEW_DEPENDENCIES:
                continue
            if key in seen or d.tag!=tag('dependency') or d.attrib or (d.text or '').strip():
                return False
            seen.add(key)
            expected={tag('groupId'):key[0],tag('artifactId'):key[1],tag('version'):APPROVED_NEW_DEPENDENCIES[key]}
            if len(d)!=3 or any(c.attrib or len(c) for c in d):
                return False
            if {c.tag:(c.text or '').strip() for c in d}!=expected:
                return False
            deps.remove(d)
        return compiler_pom_policy(ET.tostring(tree, encoding='unicode'),original_pom)
    except (ET.ParseError, ValueError, AttributeError, TypeError):
        return False


def workspace_policy(directory, base_hashes, main_files, original_pom):
    try:
        current = file_hashes(directory)
        changed = sorted(k for k in base_hashes.keys() | current.keys() if base_hashes.get(k) != current.get(k))
        forbidden = [k for k in changed if k != 'pom.xml' and not (k in main_files and k in current)]
        if forbidden:
            return False, 'Unexpected files or original tests changed', changed
        if not pom_policy((directory / 'pom.xml').read_text(encoding='utf-8'),original_pom):
            return False, 'POM outside approved build/dependency policy', changed
        return True, 'Workspace policy passed', changed
    except (OSError, ValueError, UnicodeError) as exc:
        return False, type(exc).__name__, []


def scope_path(workspace, value):
    if not isinstance(value,str) or not value.strip() or is_link(workspace):
        return None
    p = Path(value)
    p = p if p.is_absolute() else workspace/p
    try:
        relative = p.absolute().relative_to(workspace.absolute())
        if '..' in relative.parts:
            return None
        cursor=workspace
        for part in relative.parts:
            if ':' in part:
                return None
            cursor=cursor/part
            if is_link(cursor):
                return None
        return p.resolve().relative_to(workspace.resolve()).as_posix()
    except (OSError, ValueError):
        return None


def permission_decision(workspace, kind, path, readable, writable, managed=False):
    if managed or kind not in ('read','write'):
        return False
    relative=scope_path(workspace,path)
    if relative is None:
        return False
    if kind=='read':
        return relative=='.' or relative in readable or any(k.startswith(relative.rstrip('/')+'/') for k in readable)
    return relative in writable and (workspace/relative).is_file()


def make_permission_handler(workspace, trace, readable, writable):
    from copilot.rpc import PermissionDecisionApproveOnce, PermissionDecisionReject
    def handler(request, invocation):
        kind=getattr(request,'kind',None)
        kind=getattr(kind,'value',kind)
        path=getattr(request,'file_name',None) if kind=='write' else getattr(request,'path',None)
        if not isinstance(path,str):
            path=getattr(request,'file_name',None) or getattr(request,'path',None)
        relative=scope_path(workspace,path)
        approved=permission_decision(workspace,kind,path,readable,writable,getattr(request,'managed_approval_required',False))
        trace['permissions'].append({'kind':str(kind),'approved':approved,'path_in_scope':relative is not None,
                                     'target':relative if relative in readable or relative in writable else 'other'})
        return PermissionDecisionApproveOnce() if approved else PermissionDecisionReject(feedback='Only scoped reads and edits to permitted existing files are allowed. No shell or external actions.')
    return handler


def class_versions(classes):
    result = {}
    if not classes.is_dir():
        return result
    for p in sorted(classes.rglob('*.class')):
        if is_link(p):
            raise ValueError('Unexpected class link')
        with p.open('rb') as stream:
            header = stream.read(8)
        if len(header)!=8 or header[:4]!=b'\xca\xfe\xba\xbe':
            raise ValueError('Invalid class file header')
        result[p.relative_to(classes).as_posix()] = struct.unpack('>H', header[6:8])[0]
    return result


def read_test_reports(reports):
    identities = Counter()
    tests = failures = errors = skipped = 0
    if not reports.is_dir():
        return dict(tests=0,failures=0,errors=0,skipped=0,identities={})
    for p in sorted(reports.glob('TEST-*.xml')):
        if is_link(p) or p.stat().st_size > 10_000_000:
            raise ValueError('Unsafe or oversized report')
        raw=p.read_bytes()
        if b'<!DOCTYPE' in raw.upper() or b'<!ENTITY' in raw.upper():
            raise ValueError('Unsafe XML report')
        suite = ET.fromstring(raw)
        if suite.tag != 'testsuite':
            raise ValueError('Unexpected Surefire XML shape')
        tests += int(suite.attrib.get('tests',0))
        failures += int(suite.attrib.get('failures',0))
        errors += int(suite.attrib.get('errors',0))
        skipped += int(suite.attrib.get('skipped',0))
        for case in suite.findall('testcase'):
            identities[case.attrib.get('classname','')+'::'+case.attrib.get('name','')] += 1
    if tests != sum(identities.values()):
        raise ValueError('Test count and testcase identities disagree')
    return dict(tests=tests,failures=failures,errors=errors,skipped=skipped,identities=dict(identities))


def result(status, reason, seconds=0.0, **extra):
    return dict(status=status,reason=reason,seconds=round(seconds,3),**extra)


def acceptance_gate(build, baseline):
    if build['status'] != 'PASS':
        return build
    if build['test_report']['identities'] != baseline['test_report']['identities']:
        return {**build,'status':'FAIL','reason':'original_test_identities_changed'}
    if not set(baseline['class_versions']) <= set(build['class_versions']):
        return {**build,'status':'FAIL','reason':'original_class_files_missing'}
    return {**build,'reason':'repository_acceptance_pass'}


def interpret(out, java, evidence_dir, changed):
    # Lazy imports keep deterministic policy tests independent of Azure SDK.
    from migration_agent_harness.evaluation.azure_sessions import classify_transport, materialize_evidence
    from migration_agent_harness.benchmarking.persistence import atomic_json
    status,reason=classify_transport(out)
    elapsed=out['elapsed_seconds']
    r=out.get('remote') or {}
    (evidence_dir/'maven.log').write_text(r.get('log',''),encoding='utf-8')
    if status!='PASS':
        return result(status,reason,elapsed,exit_code=r.get('exit_code'),changed=changed)
    try:
        reports_dir,classes_dir=materialize_evidence(r,evidence_dir)
        reports=read_test_reports(reports_dir)
        classes=class_versions(classes_dir)
    except (OSError,ValueError,TypeError,KeyError,ET.ParseError):
        return result('ERROR','invalid_build_evidence',elapsed)
    info=dict(test_report=reports,class_versions=classes,changed=changed,exit_code=r['exit_code'])
    atomic_json(evidence_dir/'observed-build.json',info)
    if not classes or not reports['tests'] or any(reports[k] for k in ('failures','errors','skipped')):
        return result('FAIL','missing_classes_or_tests_not_all_passed',elapsed,**info)
    if set(classes.values())!={52 if java==8 else 61}:
        return result('FAIL','wrong_bytecode_version',elapsed,**info)
    return result('PASS','build_tests_bytecode_pass',elapsed,**info)
