"""Notebook 20 V2. Actual qualification, not asserted PASS receipts.
Local Docker Linux/amd64 execution in an approved disposable environment.
No agent calls, no automatic network or cloud writes.
"""
import base64
import io
import json
import os
import re
import shutil
import stat
import subprocess
import tarfile
import tempfile
import time
import uuid
import xml.etree.ElementTree as ET
from pathlib import Path, PurePosixPath
from .core import canonical, digest, fingerprint, read, write_once, agent_input, DATASET, REVISION
from .workloads import audit_source, git
from ..evaluation.azure_sessions import snapshot
from ..controlled.repository import interpret, acceptance_gate

NS='http://maven.apache.org/POM/4.0.0'
Q=lambda n:f'{{{NS}}}{n}'
IMAGE=re.compile(r'[^@\s]+@sha256:[0-9a-f]{64}')
BANDS=('small','medium','large')
SPLITS=('development','frozen')
TARGET_FAILURES={'wrong_bytecode_version','maven_build_or_test_failure','missing_classes_or_tests_not_all_passed','original_test_identities_changed','original_class_files_missing'}


def safe_path(name):
    p=PurePosixPath(name)
    if (not name or any(ord(c)<32 for c in name) or p.is_absolute() or '\\' in name or ':' in name or any(x in ('','.','..') for x in name.split('/'))
        or any(x.lower() in ('.git','target') for x in p.parts)
        or any(x.endswith(('.', ' ')) or re.match(r'(?i)^(con|prn|aux|nul|com[1-9]|lpt[1-9])(?:\.|$)',x) for x in p.parts)):
        raise ValueError('Unsafe portable path')
    return p


def load_nomination(path):
    manifest=read(path)
    if fingerprint({k:v for k,v in manifest.items() if k!='fingerprint'})!=manifest['fingerprint']:
        raise ValueError('Nomination fingerprint mismatch')
    if manifest['metadata']['dataset']!=DATASET or manifest['metadata']['revision']!=REVISION or len(manifest['tasks'])!=300:
        raise ValueError('Unexpected dataset provenance')
    tasks=[t for t in manifest['tasks'] if t['split'] in SPLITS]
    for t in manifest['tasks']:
        if t['split'] not in (*SPLITS,'reserve'):continue
        if not re.fullmatch(r'mb20-[0-9a-f]{16}',t['task_id']) or not re.fullmatch(r'[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+',t['repo']) or any(part in ('.','..') for part in t['repo'].split('/')) or not re.fullmatch('[0-9a-f]{40}',t['commit']) or t['band'] not in BANDS or t['source_java']!=8 or t['target_java']!=17:raise ValueError('Invalid nominated source identity')
    if len({t['repo'].lower() for t in tasks})!=len(tasks):raise ValueError('Duplicate repositories')
    return manifest,tasks


def export_source(task,cache,destination,allow_fetch=False):
    """Read Git objects, not checkout hooks or ZIP restore. Reject unsafe paths."""
    audit=audit_source(task,cache,allow_fetch=allow_fetch)
    if audit['hazards']:raise ValueError('Source audit: '+', '.join(audit['hazards']))
    if not audit['production_java'] or not audit['test_files']:raise ValueError('No conventional Java/test layout')
    dest=Path(destination);dest.mkdir(parents=True,exist_ok=False)
    raw=git(cache,'ls-tree','-r','-z',task['commit']);seen=set();total=0
    for entry in raw.split(b'\0'):
        if not entry:continue
        info,name=entry.split(b'\t',1);mode,kind,obj=info.decode().split();name=name.decode('utf-8');p=safe_path(name)
        if kind!='blob' or mode not in ('100644','100755') or name.casefold() in seen:raise ValueError('Unsafe Git tree')
        seen.add(name.casefold());size=int(git(cache,'cat-file','-s',obj));total+=size
        if len(seen)>500 or total>5_000_000:raise ValueError('Source exceeds worker limits')
        data=git(cache,'cat-file','blob',obj);out=dest.joinpath(*p.parts);out.parent.mkdir(parents=True,exist_ok=True)
        with out.open('xb') as f:f.write(data)
    archive,files=snapshot(dest)
    return {**audit,'archive_sha256':digest(archive),'file_hashes':files}


def parse_pom(text):
    if re.search(r'<!\s*(?:DOCTYPE|ENTITY)\b',text,re.I):raise ValueError('Unsafe XML')
    tree=ET.fromstring(text)
    if tree.tag!=Q('project'):raise ValueError('Unsupported POM namespace')
    if any((n.tail or '').strip() for n in tree.iter()):raise ValueError('Mixed XML content')
    return tree


def child(node,name):
    matches=node.findall(Q(name))
    if len(matches)>1:raise ValueError('Duplicate '+name)
    return matches[0] if matches else ET.SubElement(node,Q(name))


def shape(node):
    return [node.tag,sorted(node.attrib.items()),(node.text or '').strip(),[shape(c) for c in node]]


def target_pom(original, upgrades=(), *, surefire=False):
    """Deterministic, narrowly scoped compiler change + reviewed direct version alternatives.
    Does not remove exclusions, change tests, or solve Java source compatibility.
    """
    tree=parse_pom(original);build=child(tree,'build');plugins=child(build,'plugins')
    comp=[p for p in plugins.findall(Q('plugin')) if p.findtext(Q('artifactId'))=='maven-compiler-plugin' and p.findtext(Q('groupId'),'org.apache.maven.plugins')=='org.apache.maven.plugins']
    if len(comp)>1:raise ValueError('Ambiguous compiler plugin')
    if comp:p=comp[0]
    else:
        p=ET.SubElement(plugins,Q('plugin'));child(p,'groupId').text='org.apache.maven.plugins';child(p,'artifactId').text='maven-compiler-plugin'
    if p.find(Q('executions')) is not None:raise ValueError('Compiler execution overrides require manual policy design')
    child(p,'version').text='3.11.0';conf=child(p,'configuration')
    for key in ('source','target','release'):
        for n in conf.findall(Q(key)):
            if n.attrib or len(n):raise ValueError('Complex compiler option')
            conf.remove(n)
    child(conf,'release').text='17'
    if surefire:
        matches=[p for p in plugins.findall(Q('plugin')) if p.findtext(Q('artifactId'))=='maven-surefire-plugin' and p.findtext(Q('groupId'),'org.apache.maven.plugins')=='org.apache.maven.plugins']
        if len(matches)>1:raise ValueError('Ambiguous Surefire plugin')
        if matches:sf=matches[0]
        else:
            sf=ET.SubElement(plugins,Q('plugin'));child(sf,'groupId').text='org.apache.maven.plugins';child(sf,'artifactId').text='maven-surefire-plugin'
        child(sf,'version').text='3.2.5'
    for change in upgrades:
        if set(change)!={'groupId','artifactId','from','to'} or not all(re.fullmatch(r'[A-Za-z0-9_.-]+',v) for v in change.values()):raise ValueError('Explicit literal dependency version changes only')
        deps=tree.findall('./'+Q('dependencies')+'/'+Q('dependency'))+tree.findall('./'+Q('dependencyManagement')+'/'+Q('dependencies')+'/'+Q('dependency'))
        matches=[d for d in deps if d.findtext(Q('groupId'))==change['groupId'] and d.findtext(Q('artifactId'))==change['artifactId'] and d.findtext(Q('version'))==change['from']]
        if change['to'].upper() in ('LATEST','RELEASE') or change['to'].upper().endswith('-SNAPSHOT'):raise ValueError('Target dependency version must be immutable')
        if len(matches)!=1:raise ValueError('Dependency version not unique/literal')
        child(matches[0],'version').text=change['to']
    ET.register_namespace('',NS)
    return ET.tostring(tree,encoding='unicode')


def make_policy(source,source_receipt,alternatives=(),*,surefire=False):
    source=Path(source);original=(source/'pom.xml').read_text(encoding='utf-8')
    if len(alternatives)>3 or type(surefire) is not bool:raise ValueError('At most three reviewed dependency alternatives and explicit Surefire boolean')
    variants=[original,target_pom(original)]+[target_pom(original,a) for a in alternatives]
    if surefire:variants += [target_pom(original,a,surefire=True) for a in [[],*alternatives]]
    return {'source_sha256':source_receipt['archive_sha256'],'original_files':source_receipt['file_hashes'],
            'writable':sorted(source_receipt['production_java']+['pom.xml']),
            'pom_shapes':[fingerprint(shape(parse_pom(v))) for v in variants],
            'variants':variants,'dependency_alternatives':list(alternatives),
            'compiler_version':'3.11.0','target_release':17,'surefire_upgrade_allowed':surefire,'policy_version':'strict-pom-variants-v1'}


def workspace_policy(directory,policy):
    try:
        _,current=snapshot(directory);old=policy['original_files'];changed=sorted(k for k in set(old)|set(current) if old.get(k)!=current.get(k))
        if any(k not in policy['writable'] or k not in current or k not in old for k in changed):return False,'protected_file_changed',changed
        pom=Path(directory)/'pom.xml'
        if fingerprint(shape(parse_pom(pom.read_text(encoding='utf-8-sig')))) not in policy['pom_shapes']:return False,'unapproved_pom_variant',changed
        return True,'policy_pass',changed
    except (OSError,ValueError,ET.ParseError,UnicodeError):return False,'unsafe_workspace',[]


def command(args,*,input_bytes=None,timeout=900):
    p=subprocess.run(args,input=input_bytes,capture_output=True,timeout=timeout)
    if p.returncode:raise RuntimeError(f'{args[0]} command failed ({p.returncode}): '+p.stderr[-3000:].decode(errors='replace'))
    return p.stdout


def image_info(image):
    return json.loads(command(['docker','image','inspect',image]))[0]


def docker_build(context,dockerfile,base,tag):
    if not IMAGE.fullmatch(base):raise ValueError('Base must be registry digest')
    command(['docker','build','--platform','linux/amd64','--network','none','--pull=false','--build-arg','BASE_IMAGE='+base,'-f',str(dockerfile),'-t',tag,str(context)],timeout=1800)
    info=image_info(tag)
    if info['Os']!='linux' or info['Architecture']!='amd64':raise ValueError('Expected Linux amd64')
    return info['Id']


def docker_limits(network):
    return ['--platform','linux/amd64','--network',network,'--cap-drop','ALL','--security-opt','no-new-privileges','--user','65534:65534','--memory','3g','--cpus','2','--pids-limit','256','--pull','never']


def extract_cache_tar(raw,dest):
    """Do not trust container-provided archive paths. No tar.extractall."""
    dest=Path(dest);dest.mkdir(exist_ok=False);seen=set();total=0;catalog={}
    with tarfile.open(fileobj=io.BytesIO(raw) if isinstance(raw,bytes) else raw,mode='r:*') as tar:
        for m in tar:
            name=m.name.rstrip('/');p=safe_path(name)
            if p.parts[0]!='m2':raise ValueError('Unexpected cache root')
            rel=p.parts[1:]
            if not rel:
                if not m.isdir():raise ValueError('Invalid cache root')
                continue
            key='/'.join(rel)
            if key.casefold() in seen:raise ValueError('Duplicate cache path')
            seen.add(key.casefold());out=dest.joinpath(*rel)
            if len(seen)>50_000:raise ValueError('Cache entry limit exceeded')
            if m.isdir():out.mkdir(parents=True,exist_ok=True);continue
            if not m.isfile() or m.issparse():raise ValueError('Non-regular cache member')
            total+=m.size
            if total>1_000_000_000 or len(seen)>50_000:raise ValueError('Cache bounds exceeded')
            if key.endswith(('.lastUpdated','.lock')):continue
            data=tar.extractfile(m).read();out.parent.mkdir(parents=True,exist_ok=True)
            with out.open('xb') as f:f.write(data)
            catalog[key]=digest(data)
    if not any(k.endswith('.jar') for k in catalog):raise ValueError('Empty dependency cache')
    return catalog


def seed_cache(source,policy,seed_image,network,context,*,approval):
    """Actual networked Maven runs. Operator must provide enforced egress boundary.
    Named Docker network alone is NOT a firewall. Use approved disposable VM.
    """
    if approval!='APPROVED_ISOLATED_MAVEN_CENTRAL_ONLY' or network in ('','bridge','host','none','default'):
        raise ValueError('Explicit isolated acquisition network approval required')
    command(['docker','network','inspect',network]);raw,files=snapshot(source)
    if files!=policy['original_files']:raise ValueError('Source changed after review')
    name='mb20seed-'+uuid.uuid4().hex[:12]
    request={'archive':base64.b64encode(raw).decode(),'variants':[{'java':8 if i==0 else 17,'pom':p} for i,p in enumerate(policy['variants'])]}
    try:
        command(['docker','create','-i','--name',name,*docker_limits(network),seed_image])
        logs=json.loads(command(['docker','start','-ai',name],input_bytes=(canonical(request)+'\n').encode(),timeout=450*len(request['variants'])))
        if not logs or logs[0]['exit_code']!=0 or logs[0]['timed_out']:return {'status':'ERROR','reason':'online_baseline_failed','runs':logs},None
        # docker cp to stdout yields tar; do not extract with Docker on host.
        with tempfile.TemporaryFile() as cache_tar:
            p=subprocess.run(['docker','cp',name+':/work/m2','-'],stdout=cache_tar,stderr=subprocess.PIPE,timeout=300)
            if p.returncode or cache_tar.tell()>1_100_000_000:raise ValueError('Cache export failed or exceeds bound')
            cache_tar.seek(0);catalog=extract_cache_tar(cache_tar,Path(context)/'m2')
        return {'status':'PASS','runs':logs},catalog
    finally:
        subprocess.run(['docker','rm','-f',name],capture_output=True,timeout=60)


def offline_build(source,image,java,folder):
    """Same worker code as ACA, network none; raw output and interpreted verdict.
    No host filesystem mounts, no secrets, bounded container resources.
    """
    folder=Path(folder);folder.mkdir(parents=True,exist_ok=False);raw,files=snapshot(source);h=digest(raw)
    (folder/'candidate.zip').write_bytes(raw)
    write_once(folder/'snapshot.json',{'archive_sha256':h,'file_hashes':files})
    req={'archive':base64.b64encode(raw).decode(),'file_hashes':files,'java':java}
    name='mb20check-'+uuid.uuid4().hex[:12];start=time.monotonic()
    out={'archive_sha256':h,'file_hashes':files,'java':java,'remote':None,'image_id':image}
    try:
        result=command(['docker','run','--rm','-i','--name',name,*docker_limits('none'),'--entrypoint','python3',image,'-B','/opt/executor/offline.py'],input_bytes=(canonical(req)+'\n').encode(),timeout=360)
        remote=json.loads(result)
        if remote.get('archive_sha256')!=h or remote.get('java')!=java or remote.get('protocol')!='mb18-v1':raise ValueError('Worker evidence mismatch')
        out['remote']=remote
    except (RuntimeError,ValueError,subprocess.TimeoutExpired) as exc:out['error']='local_container_or_evidence_error';out['error_type']=type(exc).__name__
    finally:
        subprocess.run(['docker','rm','-f',name],capture_output=True,timeout=60)
    out['elapsed_seconds']=round(time.monotonic()-start,3);write_once(folder/'remote.json',out)
    verdict=interpret(out,java,folder,[]);verdict['archive_sha256']=h;write_once(folder/'verdict.json',verdict)
    return verdict


def evaluate_target(verdict,baseline):
    return acceptance_gate(verdict,baseline)


def controls(source,policy,baseline):
    """Actual policy mutation tests + negative controls on observed baseline evidence.
    Not a new Java 17 build or a forged positive candidate.
    """
    from copy import deepcopy
    with tempfile.TemporaryDirectory() as tmp:
        w=Path(tmp)/'repo';shutil.copytree(source,w)
        protected=next(k for k in policy['original_files'] if k.startswith('src/test/'))
        with (w/protected).open('ab') as f:f.write(b'\n')
        rejected=not workspace_policy(w,policy)[0]
        shutil.copy2(Path(source)/protected,w/protected)
        pom=w/'pom.xml';pom.write_text(policy['variants'][1],encoding='utf-8',newline='')
        target_allowed=workspace_policy(w,policy)[0]
        pom.write_text(policy['variants'][1].replace('<release>17</release>','<release>8</release>'),encoding='utf-8')
        # If transformed variant happens to equal original, use an unauthorized test-skip property.
        tree=parse_pom(policy['variants'][1]);child(child(tree,'properties'),'skipTests').text='true';pom.write_text(ET.tostring(tree,encoding='unicode'),encoding='utf-8')
        pom_rejected=not workspace_policy(w,policy)[0]
    missing=deepcopy(baseline);missing['test_report']['identities']={}
    missing_class=deepcopy(baseline);missing_class['class_versions']={}
    return {'protected_edit_rejected':rejected,'approved_target_pom_allowed':target_allowed,'unapproved_pom_rejected':pom_rejected,
            'missing_test_identity_rejected':acceptance_gate(missing,baseline)['status']=='FAIL',
            'missing_class_rejected':acceptance_gate(missing_class,baseline)['status']=='FAIL',
            'baseline_positive':baseline['status']=='PASS' and bool(baseline.get('class_versions')) and set(baseline['class_versions'].values())=={52},
            'wrong_bytecode_rejected':bool(baseline.get('class_versions')) and set(baseline['class_versions'].values())!={61}}


def prepare(task,cache,folder,*,allow_fetch=False,alternatives=(),surefire=False):
    """Prepare a reviewable source/policy contract, without Maven or model calls."""
    folder=Path(folder);folder.mkdir(parents=True,exist_ok=False)
    try:
        source=export_source(task,cache,folder/'source',allow_fetch)
        write_once(folder/'source.json',source)
        policy=make_policy(folder/'source',source,alternatives,surefire=surefire)
        write_once(folder/'policy.json',policy)
        for i,pom in enumerate(policy['variants']):
            (folder/f'pom-variant-{i}.xml').write_text(pom,encoding='utf-8',newline='')
        result={'status':'READY_FOR_REVIEW','task_id':task['task_id'],'commit':task['commit'],
                'source_sha256':digest((folder/'source.json').read_bytes()),'policy_sha256':digest((folder/'policy.json').read_bytes())}
        write_once(folder/'preparation.json',result)
        write_once(folder/'review-template.json',{**result,'reviewed_by':'','license_reviewed':False,'build_plugins_and_parents_reviewed':False,
                   'policy_and_dependencies_reviewed':False,'notes':''})
        return result
    except (ValueError,RuntimeError,OSError,ET.ParseError,subprocess.SubprocessError) as exc:
        result={'status':'EXCLUDED' if isinstance(exc,(ValueError,ET.ParseError)) else 'PENDING','task_id':task['task_id'],'commit':task['commit'],'reason':type(exc).__name__, 'detail':str(exc)[:1000]}
        write_once(folder/'preparation.json',result);return result


def check_review(folder):
    folder=Path(folder);r=read(folder/'review.json');p=read(folder/'preparation.json')
    if p['status']!='READY_FOR_REVIEW' or any(r.get(k)!=p[k] for k in ('task_id','commit','source_sha256','policy_sha256')):
        raise ValueError('Review does not match prepared source/policy')
    for k in ('license_reviewed','build_plugins_and_parents_reviewed','policy_and_dependencies_reviewed'):
        if r.get(k) is not True:raise ValueError('Missing explicit '+k)
    if not str(r.get('reviewed_by','')).strip() or not str(r.get('notes','')).strip():raise ValueError('Reviewer and review notes required')
    for f in ('source','policy'):
        if digest((folder/(f+'.json')).read_bytes())!=p[f+'_sha256']:raise ValueError('Prepared evidence changed')
    policy=read(folder/'policy.json');raw,files=snapshot(folder/'source')
    if digest(raw)!=policy['source_sha256'] or files!=policy['original_files']:raise ValueError('Source changed after review')
    return p,policy,r


def _license_identifier(text):
    normalized=text.lower()
    if 'mit license' in normalized and 'permission is hereby granted' in normalized:
        return 'MIT'
    if 'apache license' in normalized and 'version 2.0' in normalized:
        return 'Apache-2.0'
    if 'isc license' in normalized and 'permission to use, copy, modify, and/or distribute' in normalized:
        return 'ISC'
    return None


def _pom_plugins(tree):
    build=tree.find(Q('build'))
    if build is None:return [],[]
    management=build.find(Q('pluginManagement'))
    managed={}
    if management is not None:
        managed_plugins=management.find(Q('plugins'))
        if managed_plugins is not None:
            for plugin in managed_plugins.findall(Q('plugin')):
                group=plugin.findtext(Q('groupId')) or 'org.apache.maven.plugins'
                artifact=plugin.findtext(Q('artifactId'))
                if artifact:
                    managed[(group,artifact)]=plugin.findtext(Q('version'))
    plugins_node=build.find(Q('plugins'))
    plugins=[]
    if plugins_node is not None:
        for plugin in plugins_node.findall(Q('plugin')):
            group=plugin.findtext(Q('groupId')) or 'org.apache.maven.plugins'
            artifact=plugin.findtext(Q('artifactId'))
            if artifact:
                plugins.append((group,artifact,plugin.findtext(Q('version')) or managed.get((group,artifact)),plugin))
    declared=[]
    for (group,artifact),version in managed.items():
        if not any((g,a)==(group,artifact) for g,a,_,_ in plugins):
            declared.append((group,artifact,version,None))
    return plugins,declared


def static_preparation_review(folder):
    """Create advisory, read-only review evidence for a prepared Maven task."""
    folder=Path(folder)
    preparation=read(folder/'preparation.json')
    if preparation.get('status')!='READY_FOR_REVIEW':
        raise ValueError('Static review requires READY_FOR_REVIEW preparation')
    source_receipt=read(folder/'source.json')
    policy=read(folder/'policy.json')
    source_dir=folder/'source'
    findings=[]
    cannot_verify=[
        'Resolved project dependency tree and Maven build-plugin transitive dependencies are not included in the prepared artifacts; inspect their POMs/descriptors before approval.',
        'Static inspection cannot establish that plugin goals, extensions, annotation processors, or tests are safe to execute, and no build was run.',
        'Current CVE/advisory status, artifact provenance/signatures, and Maven settings/repository mirrors were not verified.',
    ]
    blockers=[]

    if digest((folder/'source.json').read_bytes())!=preparation.get('source_sha256'):
        blockers.append('source.json hash does not match preparation.json')
    if digest((folder/'policy.json').read_bytes())!=preparation.get('policy_sha256'):
        blockers.append('policy.json hash does not match preparation.json')
    try:
        archive,files=snapshot(source_dir)
        if digest(archive)!=policy.get('source_sha256') or files!=policy.get('original_files'):
            blockers.append('prepared source tree does not match the policy source hash/file inventory')
        if files!=source_receipt.get('file_hashes'):
            blockers.append('source.json file inventory does not match the prepared source tree')
    except (OSError,ValueError,UnicodeError) as exc:
        files={}
        blockers.append(f'prepared source tree could not be inspected: {type(exc).__name__}')

    try:
        original_text=(source_dir/'pom.xml').read_text(encoding='utf-8-sig')
        original=parse_pom(original_text)
        variants=policy.get('variants',[])
        policy_shapes=policy.get('pom_shapes',[])
        actual_shapes=[fingerprint(shape(parse_pom(text))) for text in variants]
        if not variants or actual_shapes!=policy_shapes:
            blockers.append('generated POM variants do not match the recorded allowed POM shapes')
        elif fingerprint(shape(parse_pom(variants[0])))!=fingerprint(shape(original)):
            blockers.append('first generated POM variant is not the original POM')
        expected_variants=[original_text,target_pom(original_text)]
        alternatives=policy.get('dependency_alternatives',[])
        expected_variants.extend(target_pom(original_text,changes) for changes in alternatives)
        if policy.get('surefire_upgrade_allowed'):
            expected_variants.extend(target_pom(original_text,changes,surefire=True) for changes in [[],*alternatives])
        expected_shapes=[fingerprint(shape(parse_pom(text))) for text in expected_variants]
        if expected_shapes!=policy_shapes:
            blockers.append('POM variants do not match the narrow compiler/dependency policy generated from the original POM')
        for index,text in enumerate(variants):
            generated=folder/f'pom-variant-{index}.xml'
            if not generated.is_file() or generated.read_text(encoding='utf-8-sig')!=text:
                blockers.append(f'generated POM variant {index} is missing or differs from policy.json')
                break
        expected_writable=sorted(source_receipt.get('production_java',[])+['pom.xml'])
        if policy.get('writable')!=expected_writable:
            blockers.append('writable-file policy is broader or differs from the prepared production-source inventory')
        if policy.get('original_files')!=source_receipt.get('file_hashes'):
            blockers.append('policy original-file hashes differ from source.json')

        parent=original.find(Q('parent'))
        if parent is not None:
            coords=':'.join((parent.findtext(Q('groupId')) or '?',parent.findtext(Q('artifactId')) or '?',parent.findtext(Q('version')) or '?'))
            relpath=parent.findtext(Q('relativePath'))
            findings.append(f'Parent POM declared: {coords}; relativePath={relpath or "(Maven default)"}.')
            blockers.append('parent POM is not independently resolved and reviewed')
        else:
            findings.append('Original POM declares no parent POM.')

        pom_licenses=[(n.findtext(Q('name')) or '').strip() for n in original.findall('./'+Q('licenses')+'/'+Q('license'))]
        license_file=source_dir/'LICENSE'
        detected=_license_identifier(license_file.read_text(encoding='utf-8',errors='replace')) if license_file.is_file() else None
        if detected:
            findings.append(f'LICENSE text identifies {detected}.')
            normalized_names={name.lower().replace(' license','').strip() for name in pom_licenses}
            if pom_licenses and detected.lower() not in normalized_names:
                blockers.append(f'LICENSE text ({detected}) does not match POM license metadata ({", ".join(pom_licenses)})')
        else:
            blockers.append('LICENSE file is absent or its license text is not recognized by the static checker')
        if pom_licenses:
            findings.append('POM license metadata: '+', '.join(pom_licenses)+'.')
        else:
            findings.append('POM does not declare license metadata.')

        plugins,managed_only=_pom_plugins(original)
        plugin_rows=plugins+managed_only
        if plugin_rows:
            formatted=[]
            for group,artifact,version,plugin in plugin_rows:
                label=f'{group}:{artifact}:{version or "UNPINNED"}'
                formatted.append(label)
                if (not version or '${' in version or version.upper() in ('LATEST','RELEASE')
                    or version.upper().endswith('-SNAPSHOT')):
                    blockers.append(f'build plugin version is missing or non-literal: {label}')
                elif re.search(r'-(?:m|rc)\d',version,re.IGNORECASE):
                    blockers.append(f'pre-release build plugin version requires manual review: {label}')
            findings.append('Declared build plugins/pluginManagement: '+', '.join(formatted)+'.')
            build=original.find(Q('build'))
            plugin_nodes=[]
            if build is not None:
                for container in (build.find(Q('plugins')),
                                  build.find('./'+Q('pluginManagement')+'/'+Q('plugins'))):
                    if container is not None:
                        plugin_nodes.extend(container.findall(Q('plugin')))
            properties_node=original.find(Q('properties'))
            properties={node.tag.split('}',1)[-1]:node.text for node in properties_node} if properties_node is not None else {}
            compiler_settings=[]
            for plugin in plugin_nodes:
                if plugin.findtext(Q('artifactId'))!='maven-compiler-plugin':
                    continue
                configuration=plugin.find(Q('configuration'))
                if configuration is None:
                    continue
                for setting in ('source','target','release'):
                    value=configuration.findtext(Q(setting))
                    if value:
                        match=re.fullmatch(r'\$\{([^}]+)\}',value.strip())
                        if match and properties.get(match.group(1)):
                            value=f'{value} ({match.group(1)}={properties[match.group(1)]})'
                        compiler_settings.append(f'{setting}={value}')
            if compiler_settings:
                findings.append('Original compiler configuration: '+', '.join(compiler_settings)+'.')
            explicit_plugin_dependencies=set()
            for plugin in plugin_nodes:
                plugin_key=':'.join((plugin.findtext(Q('groupId'),'org.apache.maven.plugins'),
                                     plugin.findtext(Q('artifactId')) or '?'))
                plugin_deps=plugin.find(Q('dependencies'))
                if plugin_deps is not None:
                    for dep in plugin_deps.findall(Q('dependency')):
                        dep_coords=':'.join((dep.findtext(Q('groupId'),'?'),dep.findtext(Q('artifactId'),'?'),
                                             dep.findtext(Q('version')) or 'UNPINNED'))
                        explicit_plugin_dependencies.add(f'{plugin_key} -> {dep_coords}')
                if (plugin.findtext(Q('extensions')) or 'false').lower()=='true':
                    findings.append(f'Build extension enabled for {plugin_key}; inspect its startup behavior and dependency chain.')
                    blockers.append(f'build extension requires manual plugin/transitive review: {plugin_key}')
                for execution in plugin.findall('./'+Q('executions')+'/'+Q('execution')):
                    goals=[goal.text for goal in execution.findall('./'+Q('goals')+'/'+Q('goal')) if goal.text]
                    if goals:
                        findings.append(f'Configured plugin execution {plugin_key}: {", ".join(goals)}.')
            for plugin_dependency in sorted(explicit_plugin_dependencies):
                findings.append(f'Explicit build-plugin dependency: {plugin_dependency}.')
        else:
            blockers.append('No Maven build-plugin inventory could be extracted from the original POM')

        profiles=original.findall('./'+Q('profiles')+'/'+Q('profile'))
        if profiles:
            profile_ids=[profile.findtext(Q('id')) or '(unnamed)' for profile in profiles]
            findings.append('POM profiles may alter build inputs: '+', '.join(profile_ids)+'.')
            blockers.append('active Maven profiles and their dependency/plugin changes were not resolved')
        for repository_section in ('repositories','pluginRepositories'):
            repository_urls=[node.findtext(Q('url')) or '(URL unresolved)'
                             for node in original.findall('./'+Q(repository_section)+'/'+Q('repository'))]
            if repository_urls:
                findings.append(f'{repository_section} declared: '+', '.join(repository_urls)+'.')
                blockers.append(f'{repository_section} require independent trust and egress review')

        dependencies=[]
        managed_versions={}
        managed_node=original.find('./'+Q('dependencyManagement')+'/'+Q('dependencies'))
        if managed_node is not None:
            for dep in managed_node.findall(Q('dependency')):
                key=(dep.findtext(Q('groupId')),dep.findtext(Q('artifactId')))
                version=dep.findtext(Q('version'))
                if key[0] and key[1] and version and dep.findtext(Q('type'))!='pom':
                    managed_versions[key]=version
        bom_imports=[]
        if managed_node is not None:
            bom_imports=[f'{dep.findtext(Q("groupId"))}:{dep.findtext(Q("artifactId"))}:{dep.findtext(Q("version"))}'
                         for dep in managed_node.findall(Q('dependency'))
                         if dep.findtext(Q('scope'))=='import' and dep.findtext(Q('type'))=='pom']
        for section in ('dependencies','dependencyManagement'):
            nodes=original.findall('./'+Q(section)+'/'+Q('dependency')) if section=='dependencies' else original.findall('./'+Q(section)+'/'+Q('dependencies')+'/'+Q('dependency'))
            for dep in nodes:
                group=dep.findtext(Q('groupId')) or '?'
                artifact=dep.findtext(Q('artifactId')) or '?'
                version=dep.findtext(Q('version'))
                if not version and section=='dependencies':
                    version=managed_versions.get((group,artifact))
                    if not version:
                        reason='not declared or locally managed'
                        if bom_imports:
                            reason+='; imported BOMs require artifact resolution: '+', '.join(bom_imports)
                        blockers.append(f'dependency version for {group}:{artifact} is {reason}')
                        cannot_verify.append(f'Effective version of {group}:{artifact} is not stated in the source POM.')
                        version='unresolved'
                version=version or 'BOM/import-managed'
                scope=dep.findtext(Q('scope')) or 'compile'
                dependencies.append(f'{group}:{artifact}:{version} ({scope})')
                if '${' in version or version.upper() in ('LATEST','RELEASE') or version.upper().endswith('-SNAPSHOT'):
                    blockers.append(f'dependency version is non-literal or mutable: {group}:{artifact}:{version}')
        findings.append('Declared project dependencies (direct/managed only): '+('; '.join(dependencies) if dependencies else 'none')+'.')
        alternatives=policy.get('dependency_alternatives',[])
        findings.append('Policy permits only pom.xml and listed production Java files to change; dependency alternatives: '
                        +(json.dumps(alternatives,sort_keys=True) if alternatives else 'none')+'.')
        findings.append(f'Allowed generated POM variants: {len(variants)}; compiler version: {policy.get("compiler_version","unknown")}; target release: {policy.get("target_release","unknown")}.')
    except (OSError,KeyError,TypeError,ValueError,ET.ParseError,UnicodeError) as exc:
        blockers.append(f'POM or policy inspection failed: {type(exc).__name__}')

    workflow_secret_builds=[]
    mutable_actions=[]
    execution_api_hits=[]
    for name in files:
        try:
            source_file=source_dir.joinpath(*safe_path(name).parts)
            if name.startswith('.github/workflows/') and name.lower().endswith(('.yml','.yaml')):
                workflow=source_file.read_text(encoding='utf-8',errors='replace')
            elif name.lower().endswith(('.java','.py','.sh','.ps1','.bat')):
                text=source_file.read_text(encoding='utf-8',errors='replace')
                for line_number,line in enumerate(text.splitlines(),1):
                    if re.search(r'\b(?:ProcessBuilder\s*\(|Runtime\.getRuntime\s*\(\)\.exec\s*\(|System\.exit\s*\(|ScriptEngineManager\b|java\.net\.(?:Socket|URL|http)\b|HttpClient\b)',line):
                        execution_api_hits.append(f'{name}:{line_number}')
                continue
            else:
                continue
        except (OSError,ValueError):
            continue
        if re.search(r'\bmvnw?\b',workflow,re.IGNORECASE) and re.search(r'\$\{\{\s*secrets\.[A-Za-z0-9_]+\s*\}\}',workflow):
            workflow_secret_builds.append(name)
        mutable_actions.extend(f'{name}: {match.group(0)}' for match in
                               re.finditer(r'(?im)^\s*(?:-\s*)?uses:\s*[^@\s]+@v\d+(?:\.\d+)?',workflow))
    if workflow_secret_builds:
        findings.append('CI workflow runs Maven and references repository secrets: '+', '.join(workflow_secret_builds)+
                        '; verify token scope and PR trust boundaries.')
        cannot_verify.append('Effective CI secret exposure, trigger protections, and token permissions depend on repository settings not present in the prepared source.')
    if mutable_actions:
        findings.append('CI actions use mutable version tags: '+'; '.join(mutable_actions)+'.')
    if execution_api_hits:
        findings.append('Potential process/network/script execution APIs require manual source review: '+'; '.join(execution_api_hits)+'.')
        blockers.append('source references process, network, or script execution APIs')
    else:
        findings.append('Narrow source scan found no direct process/network/script execution API matches; this is not a safety guarantee.')
    findings.append('Build execution must remain in the existing isolated disposable environment, with no secrets or host mounts; dependency acquisition needs externally enforced Maven-Central-only egress, and offline checks need network none.')

    recommendation='FURTHER_INVESTIGATION' if blockers else 'APPROVAL_RECOMMENDED'
    notes=' '.join(findings)
    if blockers:
        notes+=' Static recommendation: FURTHER_INVESTIGATION. Blockers: '+'; '.join(dict.fromkeys(blockers))+'.'
    else:
        notes+=' Static recommendation: APPROVAL_RECOMMENDED for human preparation review only, not build execution.'
    if cannot_verify:
        notes+=' Unverified items are listed in cannot_verify.'
    return {
        'static_review_complete':True,
        'recommendation':recommendation,
        'reviewed_by':'',
        'notes':notes,
        'cannot_verify':cannot_verify,
        'findings':findings,
        'license_reviewed':False,
        'build_plugins_and_parents_reviewed':False,
        'policy_and_dependencies_reviewed':False,
        'source_sha256':preparation.get('source_sha256'),
        'policy_sha256':preparation.get('policy_sha256'),
    }


def build_context(infra,folder,kind):
    folder=Path(folder);folder.mkdir(exist_ok=False)
    name='Dockerfile.'+kind;shutil.copy2(Path(infra)/name,folder/name)
    shutil.copy2(Path(infra)/('seed.py' if kind=='seed' else 'offline.py'),folder)
    return folder/name


def replay(folder,expected_java):
    """Reinterpret raw worker data in new temp dir. Preserve original evidence."""
    folder=Path(folder);out=read(folder/'remote.json');snap=read(folder/'snapshot.json')
    if out['archive_sha256']!=snap['archive_sha256'] or out['file_hashes']!=snap['file_hashes'] or digest((folder/'candidate.zip').read_bytes())!=snap['archive_sha256']:
        raise ValueError('Evidence/candidate mismatch')
    remote=out.get('remote') or {}
    if remote and (remote.get('archive_sha256')!=snap['archive_sha256'] or remote.get('java')!=out['java'] or remote.get('protocol')!='mb18-v1'):
        raise ValueError('Worker identity mismatch')
    with tempfile.TemporaryDirectory() as temp:
        result=interpret(out,expected_java,Path(temp),[])
    result['archive_sha256']=snap['archive_sha256'];return result


def qualification_runs(source,policy,image,folder):
    """No agent, no human solution. Baseline, original target, approved POM probes."""
    folder=Path(folder);source=Path(source)
    baseline=offline_build(source,image,8,folder/'baseline-java8')
    if baseline['status']!='PASS':return {'status':'EXCLUDED' if baseline['status']=='FAIL' else 'PENDING','reason':'baseline_'+baseline['reason'],'baseline':baseline}
    original=evaluate_target(offline_build(source,image,17,folder/'original-java17'),baseline)
    if original['status']=='PASS':return {'status':'EXCLUDED','reason':'already_java17_compatible','baseline':baseline,'original_target':original}
    if original['status']=='ERROR' or original['reason'] not in TARGET_FAILURES:return {'status':'PENDING','reason':'target_probe_'+original['reason'],'baseline':baseline,'original_target':original}
    variants=[]
    for i,pom in enumerate(policy['variants'][1:],1):
        with tempfile.TemporaryDirectory() as tmp:
            w=Path(tmp)/'repo';shutil.copytree(source,w);(w/'pom.xml').write_text(pom,encoding='utf-8',newline='')
            if not workspace_policy(w,policy)[0]:raise ValueError('Generated variant violates policy')
            variants.append(evaluate_target(offline_build(w,image,17,folder/f'variant-{i}-java17'),baseline))
    checks=controls(source,policy,baseline)
    checks['wrong_bytecode_rejected']=replay(folder/'baseline-java8',17)['reason']=='wrong_bytecode_version'
    if not all(checks.values()):return {'status':'PENDING','reason':'acceptance_control_failed','controls':checks,'baseline':baseline,'original_target':original,'variants':variants}
    if any(v['status']=='ERROR' for v in variants):return {'status':'PENDING','reason':'approved_variant_dependency_or_infrastructure_error','controls':checks,'baseline':baseline,'original_target':original,'variants':variants}
    if not variants or any(v['status'] not in ('PASS','FAIL') for v in variants):return {'status':'PENDING','reason':'variant_inconclusive'}
    return {'status':'READY_FOR_QUALIFICATION_REVIEW','reason':'review_target_requirement_and_offline_probes','baseline':baseline,
            'original_target':original,'variants':variants,'controls':checks,'positive_java17_control':any(v['status']=='PASS' for v in variants)}


def verify_image_catalog(image,catalog):
    code="""import hashlib,json,pathlib
root=pathlib.Path('/opt/m2')
result={}
for p in sorted(root.rglob('*')):
    if p.is_symlink():raise ValueError('Cache link')
    if p.is_file():result[p.relative_to(root).as_posix()]=hashlib.sha256(p.read_bytes()).hexdigest()
print(json.dumps(result))
"""
    observed=json.loads(command(['docker','run','--rm',*docker_limits('none'),'--entrypoint','python3',image,'-I','-c',code],timeout=300))
    if observed!=catalog:raise ValueError('Final executor cache differs from acquired catalog')
    return True


def run_task(task,prepared,run,infra,base,network,*,approval):
    """Execute on explicit opt-in. A new directory per attempt, no artifact overwrite."""
    prepared=Path(prepared);run=Path(run);p,policy,review=check_review(prepared)
    if p['task_id']!=task['task_id'] or p['commit']!=task['commit']:raise ValueError('Task/preparation mismatch')
    if not IMAGE.fullmatch(base):raise ValueError('Pinned base image required')
    if approval!='APPROVED_ISOLATED_MAVEN_CENTRAL_ONLY' or network in ('','bridge','host','none','default'):raise ValueError('Approval and restricted network required')
    info=image_info(base)
    if info['Os']!='linux' or info['Architecture']!='amd64' or base not in (info.get('RepoDigests') or []):raise ValueError('Pull pinned Linux amd64 base before executing')
    run.mkdir(parents=True,exist_ok=False)
    write_once(run/'intent.json',{'task_id':task['task_id'],'commit':task['commit'],'base_image':base,'base_image_id':info['Id'],
        'prepared_source_sha256':p['source_sha256'],'prepared_policy_sha256':p['policy_sha256'],'review_sha256':digest((prepared/'review.json').read_bytes()),
        'network_name':network,'network_approval':approval,'infra_hashes':{f:digest((Path(infra)/f).read_bytes()) for f in ('seed.py','offline.py','Dockerfile.seed','Dockerfile.executor')}})
    started=time.monotonic();seed_tag='mb20-seed:'+uuid.uuid4().hex[:12];local_tag='mb20-executor:'+uuid.uuid4().hex[:12]
    try:
        with tempfile.TemporaryDirectory(prefix='mb20-context-') as tmp:
            temp=Path(tmp);seedctx=temp/'seed';execctx=temp/'executor'
            seedfile=build_context(infra,seedctx,'seed');execfile=build_context(infra,execctx,'executor')
            seed_id=docker_build(seedctx,seedfile,base,seed_tag)
            acquisition,catalog=seed_cache(prepared/'source',policy,seed_id,network,execctx,approval=approval)
            write_once(run/'acquisition.json',acquisition)
            if catalog is None:result={'status':'PENDING','reason':acquisition['reason']}
            else:
                write_once(run/'dependency_catalog.json',{'files':catalog,'catalog_sha256':fingerprint(catalog),'mirror':'https://repo.maven.apache.org/maven2','scope':'observed resolved artifacts, not SBOM or malware attestation'})
                image_id=docker_build(execctx,execfile,base,local_tag)
                verify_image_catalog(image_id,catalog)
                write_once(run/'local-image.json',{'image_id':image_id,'tag':local_tag,'base_image':base,'catalog_sha256':fingerprint(catalog),'architecture':'linux/amd64','cache_verified':True})
                result=qualification_runs(prepared/'source',policy,image_id,run)
    except (ValueError,RuntimeError,OSError,ET.ParseError,subprocess.SubprocessError) as exc:
        result={'status':'PENDING','reason':'qualification_execution_error','error_type':type(exc).__name__,'detail':str(exc)[:1200]}
    finally:
        try:subprocess.run(['docker','image','rm',seed_tag],capture_output=True,timeout=120)
        except (OSError,subprocess.SubprocessError):pass
    result['elapsed_seconds']=round(time.monotonic()-started,3)
    write_once(run/'execution-summary.json',result)
    if result['status']=='READY_FOR_QUALIFICATION_REVIEW':
        write_once(run/'qualification-review-template.json',{'task_id':task['task_id'],'execution_summary_sha256':digest((run/'execution-summary.json').read_bytes()),
            'reviewed_by':'','target_requirement_confirmed':False,'offline_probes_reviewed':False,'migration_feasible_under_policy':False,'evidence_notes':''})
    return result


def verify_execution(task,prepared,run):
    """Recompute decisive checks from captured data rather than trusting summary PASS."""
    prepared=Path(prepared);run=Path(run);p,policy,r=check_review(prepared);intent=read(run/'intent.json');s=read(run/'execution-summary.json')
    if s['status']!='READY_FOR_QUALIFICATION_REVIEW':raise ValueError('Not ready: '+s.get('reason','unknown'))
    if intent['task_id']!=task['task_id'] or intent['commit']!=task['commit'] or intent['prepared_source_sha256']!=p['source_sha256'] or intent['prepared_policy_sha256']!=p['policy_sha256'] or intent['review_sha256']!=digest((prepared/'review.json').read_bytes()):raise ValueError('Execution lineage mismatch')
    q=read(run/'qualification-review.json')
    if q['task_id']!=task['task_id'] or q['execution_summary_sha256']!=digest((run/'execution-summary.json').read_bytes()) or not str(q.get('reviewed_by','')).strip() or not str(q.get('evidence_notes','')).strip() or not all(q.get(k) is True for k in ('target_requirement_confirmed','offline_probes_reviewed','migration_feasible_under_policy')):raise ValueError('Qualification review missing or mismatched')
    baseline=replay(run/'baseline-java8',8);original=evaluate_target(replay(run/'original-java17',17),baseline)
    if baseline['status']!='PASS' or original['status']!='FAIL' or original['reason'] not in TARGET_FAILURES:raise ValueError('Baseline/target requirement not established')
    for name in ('baseline-java8','original-java17'):
        snap=read(run/name/'snapshot.json');out=read(run/name/'remote.json')
        if snap['archive_sha256']!=policy['source_sha256'] or snap['file_hashes']!=policy['original_files'] or out['java']!=(8 if name=='baseline-java8' else 17):raise ValueError('Wrong original source/toolchain')
    variants=[]
    for i,pom in enumerate(policy['variants'][1:],1):
        name=f'variant-{i}-java17';v=evaluate_target(replay(run/name,17),baseline)
        with tempfile.TemporaryDirectory() as tmp:
            w=Path(tmp)/'repo';shutil.copytree(prepared/'source',w);(w/'pom.xml').write_text(pom,encoding='utf-8',newline='');raw,files=snapshot(w)
        snap=read(run/name/'snapshot.json');out=read(run/name/'remote.json')
        if digest(raw)!=snap['archive_sha256'] or files!=snap['file_hashes'] or out['java']!=17 or v['status'] not in ('PASS','FAIL'):raise ValueError('Invalid approved variant evidence')
        variants.append(v)
    c=controls(prepared/'source',policy,baseline);c['wrong_bytecode_rejected']=replay(run/'baseline-java8',17)['reason']=='wrong_bytecode_version'
    if not all(c.values()) or not variants:raise ValueError('Acceptance controls failed')
    catalog=read(run/'dependency_catalog.json');image=read(run/'local-image.json')
    if fingerprint(catalog['files'])!=catalog['catalog_sha256'] or image['catalog_sha256']!=catalog['catalog_sha256'] or image['base_image']!=intent['base_image'] or image.get('cache_verified') is not True or not read(run/'acquisition.json')['status']=='PASS':raise ValueError('Dependency/image lineage mismatch')
    for name in ['baseline-java8','original-java17']+[f'variant-{i}-java17' for i in range(1,len(policy['variants']))]:
        if read(run/name/'remote.json').get('image_id')!=image['image_id']:raise ValueError('Build image identity mismatch')
    return {'baseline':baseline,'original_target':original,'variants':variants,'controls':c,'positive_java17_control':any(v['status']=='PASS' for v in variants),'image':image,'review':q}


def publish_image(task,prepared,run,registry,*,approved=False):
    """Push only already qualified image, with exact ID and digest readback."""
    if approved is not True or not re.fullmatch(r'[a-z0-9]+\.azurecr\.io',registry):raise ValueError('Explicit ACR approval required')
    run=Path(run);v=verify_execution(task,prepared,run);image_id=v['image']['image_id']
    receipt=run/'registry-image.json'
    if receipt.exists():
        r=read(receipt)
        if r['image_id']!=image_id or not r['image'].startswith(registry+'/') or not IMAGE.fullmatch(r['image']):raise ValueError('Registry receipt mismatch')
        return r
    tag=f'{registry}/migration-qualification/{task["task_id"]}:{image_id.split(":")[-1][:16]}'
    # Journal before the write; if interrupted reconcile manually, not silently retry.
    intent=run/'registry-intent.json'
    if intent.exists():raise ValueError('Existing registry intent; reconcile previous push before retry')
    write_once(intent,{'tag':tag,'image_id':image_id})
    command(['docker','tag',image_id,tag]);command(['docker','push',tag],timeout=1800)
    info=image_info(tag);repo=tag.rsplit(':',1)[0]
    candidates=[d for d in info.get('RepoDigests') or [] if d.startswith(repo+'@') and IMAGE.fullmatch(d)]
    if len(candidates)!=1:raise ValueError('Registry digest ambiguous; reconcile in ACR')
    pinned=candidates[0]
    command(['docker','pull','--platform','linux/amd64',pinned],timeout=1800)
    if image_info(pinned)['Id']!=image_id:raise ValueError('Registry image ID mismatch')
    r={'image':pinned,'image_id':image_id,'tag':tag,'verified_by':'docker_pull_and_image_id','platform':'linux/amd64'}
    write_once(receipt,r);return r


def admission_row(task,prepared,run,root):
    """Admit only after execution replay + reviewed requirements + registry image."""
    prepared=Path(prepared);run=Path(run);root=Path(root)
    try:
        v=verify_execution(task,prepared,run);registry=read(run/'registry-image.json')
        if registry['image_id']!=v['image']['image_id'] or not IMAGE.fullmatch(registry['image']) or registry['verified_by']!='docker_pull_and_image_id':raise ValueError('Registry digest not verified')
        policy=read(prepared/'policy.json')
        paths=[prepared/'source.json',prepared/'policy.json',prepared/'review.json',run/'intent.json',run/'acquisition.json',run/'dependency_catalog.json',run/'local-image.json',run/'registry-image.json',run/'execution-summary.json',run/'qualification-review.json']
        for name in ['baseline-java8','original-java17']+[f'variant-{i}-java17' for i in range(1,len(policy['variants']))]:
            paths += [run/name/f for f in ('snapshot.json','candidate.zip','remote.json','verdict.json')]
        record={**task,'qualification':'QUALIFIED','reason':'execution_and_review_verified','image':registry['image'],
                'source_sha256':policy['source_sha256'],'policy_sha256':digest((prepared/'policy.json').read_bytes()),
                'dependency_catalog_sha256':digest((run/'dependency_catalog.json').read_bytes()),
                'baseline_tests':v['baseline']['test_report']['tests'],'original_test_identities':v['baseline']['test_report']['identities'],
                'required_class_artifacts':sorted(v['baseline']['class_versions']),'expected_bytecode':61,
                'target_probe_reason':v['original_target']['reason'],'positive_java17_control':v['positive_java17_control'],'controls':v['controls'],
                'qualification_kind':'java17_solution_demonstrated_by_pom_probe' if v['positive_java17_control'] else 'target_requirement_verified_solution_not_demonstrated',
                'allowed_modifications':policy_instructions(policy),
                'policy_path':(prepared/'policy.json').relative_to(root).as_posix(),
                'prepared_path':prepared.relative_to(root).as_posix(),'execution_path':run.relative_to(root).as_posix(),
                'evidence':{f.relative_to(root).as_posix():digest(f.read_bytes()) for f in paths},
                'qualification_environment':'local Docker linux/amd64, no-network, existing ACA worker protocol; Azure execution not independently tested'}
        return record
    except (ValueError,KeyError,TypeError,OSError,ET.ParseError) as exc:
        reason='missing_or_invalid_qualification_evidence'
        if (run/'execution-summary.json').is_file():
            s=read(run/'execution-summary.json');reason=s.get('reason',reason)
            status='EXCLUDED' if s.get('status')=='EXCLUDED' else 'PENDING'
        elif (prepared/'preparation.json').is_file():
            s=read(prepared/'preparation.json');reason=s.get('reason',reason);status='EXCLUDED' if s.get('status')=='EXCLUDED' else 'PENDING'
        else:status='PENDING'
        return {**task,'qualification':status,'reason':reason,'detail':str(exc)[:800]}


def freeze_golden(manifest,rows,path,*,root,per_stratum=2,approved=False):
    """No partial golden file. Freeze the original nominated splits, no cherry-picking.
    Default two per band per split (12); any reduced target needs explicit approval.
    """
    if approved is not True or type(per_stratum) is not int or per_stratum not in (1,2):raise ValueError('Explicit freeze approval and 1 or 2 per stratum required')
    if fingerprint({k:v for k,v in manifest.items() if k!='fingerprint'})!=manifest['fingerprint']:raise ValueError('Nomination fingerprint mismatch')
    nominees={t['task_id']:t for t in manifest['tasks'] if t['split'] in SPLITS}
    if len(rows)!=len(nominees) or len({r['task_id'] for r in rows})!=len(rows) or set(r['task_id'] for r in rows)!=set(nominees):raise ValueError('Admission must account for every nominee')
    for r in rows:
        if any(r.get(k)!=nominees[r['task_id']][k] for k in ('repo','commit','band','split')):raise ValueError('Nomination identity/split changed')
    qualified=[r for r in rows if r['qualification']=='QUALIFIED']
    for b in BANDS:
        for s in SPLITS:
            n=sum(r['band']==b and r['split']==s for r in qualified)
            if n<per_stratum:raise ValueError(f'Insufficient qualification: {b}/{s} {n} < {per_stratum}')
    # Do not trust an externally constructed row: check mandatory evidence fields.
    for r in qualified:
        rebuilt=admission_row(nominees[r['task_id']],Path(root).joinpath(*safe_path(r['prepared_path']).parts),Path(root).joinpath(*safe_path(r['execution_path']).parts),root)
        if rebuilt!=r:raise ValueError('Admission evidence changed or not reproducible')
        if not IMAGE.fullmatch(r.get('image','')) or not r.get('original_test_identities') or not r.get('required_class_artifacts') or not r.get('evidence') or not r.get('controls') or not all(r['controls'].values()):raise ValueError('Incomplete qualified record')
    result={'dataset_id':'mb-java-repository-v1','version':'1','source_dataset':manifest['metadata'],'nomination_fingerprint':manifest['fingerprint'],
            'minimum_per_stratum':per_stratum,'tasks':sorted(qualified,key=lambda r:r['task_id']),
            'splits':{s:sorted(r['task_id'] for r in qualified if r['split']==s) for s in SPLITS},
            'calibration_reference':{'task_id':'mb-java-001','role':'previously seen; outside qualified cohort','manifest':'benchmarks/smoke/mb-java-001.json'},
            'excluded_or_pending':[{k:r[k] for k in ('task_id','repo','split','band','qualification','reason')} for r in rows if r['qualification']!='QUALIFIED']}
    result['fingerprint']=fingerprint(result);write_once(path,result);return result


def golden_projection(golden):
    """Foundry task input rows only; local manifest remains evaluator authority."""
    if fingerprint({k:v for k,v in golden.items() if k!='fingerprint'})!=golden['fingerprint']:raise ValueError('Golden fingerprint mismatch')
    if golden['dataset_id']!='mb-java-repository-v1' or golden['version']!='1':raise ValueError('Unexpected golden dataset version')
    if not golden['tasks'] or any(r['qualification']!='QUALIFIED' or r['split'] not in SPLITS or r['band'] not in BANDS for r in golden['tasks']):raise ValueError('Unqualified task in golden dataset')
    if len({r['task_id'] for r in golden['tasks']})!=len(golden['tasks']) or len({r['repo'].lower() for r in golden['tasks']})!=len(golden['tasks']):raise ValueError('Duplicate task or repository')
    if golden['splits']!={s:sorted(r['task_id'] for r in golden['tasks'] if r['split']==s) for s in SPLITS}:raise ValueError('Golden split mismatch')
    if golden['minimum_per_stratum'] not in (1,2) or any(sum(r['band']==b and r['split']==s for r in golden['tasks'])<golden['minimum_per_stratum'] for b in BANDS for s in SPLITS):raise ValueError('Golden coverage mismatch')
    return [{**agent_input(r),'split':r['split'],'dataset_fingerprint':golden['fingerprint'],'dataset_version':golden['version']} for r in golden['tasks']]


def register_golden(project,golden,path,folder,*,root,approved_sha256):
    """Register only reviewed public task rows, no judge calls, no evidence leakage."""
    from .foundry import jsonl
    path=Path(path);folder=Path(folder);rows=golden_projection(golden);verify_golden_evidence(golden,root);h=jsonl(path,rows)
    if h!=approved_sha256:raise ValueError('Review exact JSONL and approve SHA256')
    if (folder/'receipt.json').exists():
        r=read(folder/'receipt.json')
        if r['dataset_fingerprint']!=golden['fingerprint'] or r['jsonl_sha256']!=h:raise ValueError('Existing Foundry receipt mismatch')
        obj=project.datasets.get(name=r['name'],version=r['version'])
        if str(obj.id)!=r['id']:raise ValueError('Foundry dataset identity changed')
        return r
    folder.mkdir(parents=True,exist_ok=False)
    name=golden['dataset_id'];version=golden['version']
    write_once(folder/'intent.json',{'name':name,'version':version,'dataset_fingerprint':golden['fingerprint'],'jsonl_sha256':h})
    # Fixed name/version: do not overwrite an existing dataset, or assume every exception is 404.
    try:existing=project.datasets.get(name=name,version=version)
    except Exception as exc:
        if getattr(exc,'status_code',None)!=404:raise
    else:
        if existing is not None:raise ValueError('Dataset version already exists; reconcile manually')
    obj=project.datasets.upload_file(name=name,version=version,file_path=str(path))
    found=project.datasets.get(name=name,version=version)
    if not obj.id or str(obj.id)!=str(found.id):raise ValueError('Dataset readback mismatch')
    result={'name':name,'version':version,'id':str(obj.id),'dataset_fingerprint':golden['fingerprint'],'jsonl_sha256':h,'rows':len(rows),'readback':'dataset_id_verified; content download not verified'}
    write_once(folder/'receipt.json',result);return result


def expand_nomination(manifest,reserves_per_band=0):
    """Optional predeclared reserve expansion. No migration/model outcomes used.
    Keep original nominees and split assignments. New plan has a distinct fingerprint.
    """
    from copy import deepcopy
    if type(reserves_per_band) is not int or not 0<=reserves_per_band<=12 or reserves_per_band%2:raise ValueError('Use even reserve count 0..12')
    if not reserves_per_band:return manifest
    if fingerprint({k:v for k,v in manifest.items() if k!='fingerprint'})!=manifest['fingerprint']:raise ValueError('Nomination fingerprint mismatch')
    plan=deepcopy(manifest);plan['parent_nomination_fingerprint']=manifest['fingerprint'];plan['reserve_count_per_band']=reserves_per_band
    for band in BANDS:
        candidates=sorted((t for t in plan['tasks'] if t['split']=='reserve' and t['band']==band),key=lambda t:fingerprint(['nb20-v1',t['repo'].lower(),t['commit']]))
        for i,t in enumerate(candidates[:reserves_per_band]):t.update(split='development' if i%2==0 else 'frozen',reason='predeclared_reserve_nominee')
    plan.pop('fingerprint');plan['fingerprint']=fingerprint(plan);return plan


def verify_golden_evidence(golden,root):
    for task in golden['tasks']:
        for name,h in task['evidence'].items():
            path=Path(root).joinpath(*safe_path(name).parts)
            if not path.is_file() or digest(path.read_bytes())!=h:raise ValueError('Golden evidence missing or changed: '+name)
        prepared=Path(root).joinpath(*safe_path(task['prepared_path']).parts);run=Path(root).joinpath(*safe_path(task['execution_path']).parts)
        rebuilt=admission_row(task,prepared,run,root)
        if rebuilt!=task:raise ValueError('Golden record disagrees with qualification evidence')
    return True


def policy_instructions(policy):
    instruction=('Only edit existing production Java files or pom.xml. Preserve all tests and all other files. '
        'For pom.xml, keep original XML structure and unrelated settings; existing compiler plugin or append one in build/plugins; '
        'use maven-compiler-plugin 3.11.0 and a single release=17 at end of its configuration in place of source/target/release. '
        'No other compiler options, plugins, parent changes, exclusions, repositories, or dependencies may be changed.')
    if policy.get('surefire_upgrade_allowed'):instruction+=' Reviewed exception: existing maven-surefire-plugin may be upgraded to 3.2.5, or that exact plugin appended after compiler plugin if absent; preserve all original Surefire configuration.'
    if policy['dependency_alternatives']:
        instruction+=' The sole dependency-version exceptions are these reviewed complete alternative sets: '+canonical(policy['dependency_alternatives'])+'. Choose at most one complete set, with compiler change; do not combine sets.'
    return instruction


def load_qualified_task(golden,task_id,root):
    """Runner handoff. Private evaluator data must never enter agent context."""
    golden_projection(golden)
    task=next(r for r in golden['tasks'] if r['task_id']==task_id)
    prepared=Path(root).joinpath(*safe_path(task['prepared_path']).parts);run=Path(root).joinpath(*safe_path(task['execution_path']).parts)
    for name,h in task['evidence'].items():
        path=Path(root).joinpath(*safe_path(name).parts)
        if digest(path.read_bytes())!=h:raise ValueError('Evidence changed')
    verified=verify_execution(task,prepared,run);policy=read(prepared/'policy.json')
    return {'agent_input':agent_input(task),'source_directory':prepared/'source','image':task['image'],
            'evaluator_only_baseline':verified['baseline'],'evaluator_only_policy':policy,
            'readable':set(policy['original_files']),'writable':set(policy['writable']),
            'workspace_policy':lambda path:workspace_policy(path,policy)}
