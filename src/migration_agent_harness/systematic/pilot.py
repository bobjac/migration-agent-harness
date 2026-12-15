"""Notebook 21: two curated repository cases, not another qualification framework.

The runner uses the existing V2 Docker/worker/interpret/replay functions. No model
calls, resource provisioning, ACR writes or Foundry writes occur in this module.
All external operations require explicit mode/approval. The evaluator's private
reference source and evidence are never included in an agent workspace.
"""
from dataclasses import dataclass
from pathlib import Path
from copy import deepcopy
import base64
import json
import os
import shutil
import subprocess
import tempfile
import urllib.request
import uuid

from . import pilot_contract as pc


@dataclass(frozen=True)
class Config:
    root: Path
    mode: str = 'inspect'           # inspect | prepare | offline | acquire
    approved_isolated_host: bool = False
    acquisition_network: str = '' # externally enforced Maven Central-only network
    approved_restricted_egress: bool = False
    approval_note: str = ''        # real operator attestation; never generated
    base_image: str = ''           # normally discovered from Notebook 18 receipt
    attempt: str = 'r1'           # mode-specific; r2 only to retry a failed case
    allow_pull: bool = False      # opt in to authenticated pull on the trusted host


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise ValueError('Reference URL redirected; inspect the pinned source')


def _q():
    from . import qualification
    return qualification


def _read(path):
    return json.loads(Path(path).read_text(encoding='utf-8-sig'))


def _write(path, data):
    """Create-only immutable JSON. Same bytes may be reused, never overwritten."""
    path = Path(path)
    raw = (json.dumps(data, ensure_ascii=False, sort_keys=True, separators=(',', ':'), allow_nan=False)+'\n').encode()
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists():
        if path.read_bytes() != raw:
            raise ValueError(f'Existing immutable record differs: {path.name}')
    else:
        with path.open('xb') as f:
            f.write(raw)
    return pc.sha256(raw)


def _spec(root):
    return _read(root/'benchmarks/pilots/nb21-cases.json')


def _state(root):
    return root/'artifacts/q21'


def _rel(root, path):
    return Path(path).relative_to(root).as_posix()


def _resolve(root, name):
    p = Path(root).joinpath(*pc.safe_relative(name).parts)
    if not p.resolve().is_relative_to(Path(root).resolve()):
        raise ValueError('Evidence path escaped repository')
    return p


def _image_ref(value):
    import re
    return isinstance(value, str) and re.fullmatch(r'[a-z0-9]+\.azurecr\.io/[a-z0-9][a-z0-9._/-]*@sha256:[0-9a-f]{64}', value) is not None


def _discover(config, spec):
    root = Path(config.root).resolve()
    receipt = root/spec['calibration']['deployment_receipt']
    base = config.base_image
    source = 'explicit configuration' if base else None
    if not base and receipt.is_file():
        data = _read(receipt)
        value = data.get('image')
        if _image_ref(value) and value.endswith('@'+str(data.get('digest'))):
            base, source = value, _rel(root, receipt)
    if base and not _image_ref(base):
        raise ValueError('Trusted base must be the immutable ACR image digest')
    return {'base_image': base or None, 'base_image_source': source,
            'acr': base.split('/')[0] if base else None,
            'docker_cli_present': shutil.which('docker') is not None,
            'azure_cli_present': shutil.which('az') is not None,
            'calibration_manifest_present': (root/spec['calibration']['manifest']).is_file(),
            'foundry_registration_required': False}


def _download_trace(spec, case, path):
    path = Path(path)
    if path.exists():
        raw = path.read_bytes()
    else:
        url = ('https://raw.githubusercontent.com/'+spec['trace_repository']+'/'+spec['trace_revision']
               +'/'+spec['trace_directory']+'/'+case['trace_file'])
        opener = urllib.request.build_opener(NoRedirect())
        with opener.open(urllib.request.Request(url, headers={'User-Agent':'migration-harness-nb21'}), timeout=60) as response:
            raw = response.read(3_000_001)
        if len(raw) > 3_000_000:
            raise ValueError('Reference trace exceeds size bound')
        pc.parse_reference_edits(raw, case) # validate before storing
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open('xb') as f:
            f.write(raw)
    return raw


def _prepare(root, spec, case):
    q = _q()
    final = _state(root)/case['task_id']/'p1'
    record = final/'preparation.json'
    if record.exists():
        saved = _read(record)
        _verify_preparation(final, case, saved)
        return final, saved
    if final.exists():
        raise ValueError('Incomplete final preparation p1; preserve it and inspect before retry')
    final.parent.mkdir(parents=True, exist_ok=True)
    # Never strand a half-prepared p1. Failed attempts stay under a unique
    # staging directory, and the next invocation can try again.
    work = final.parent/('prep-'+uuid.uuid4().hex[:12])
    work.mkdir()
    saved = _prepare_new(root,spec,case,work)
    work.rename(final)
    return final,saved


def _prepare_new(root,spec,case,work):
    q = _q()
    record = work/'preparation.json'
    original = work/'original'
    source_receipt = q.export_source(case, _state(root)/'git'/case['task_id'], original, allow_fetch=True)
    # Source is pinned and inspected by the existing V2 export. Verify known
    # Apache license text from actual tree, not just dataset metadata.
    license_path = original/pc.safe_relative(case['license_file'])
    license_text = license_path.read_text(encoding='utf-8', errors='strict').lower()
    if 'apache license' not in license_text or 'version 2.0' not in license_text:
        raise ValueError('Expected Apache 2.0 license text is absent')
    if pc.tree_hashes(original) != source_receipt['file_hashes']:
        raise ValueError('Exported source differs from V2 source receipt')
    raw = _download_trace(spec, case, _state(root)/'private'/case['task_id']/'trace.json')
    edits = pc.parse_reference_edits(raw, case)
    baseline = work/'baseline'; reference = work/'reference'; start = work/'start'
    shutil.copytree(original, baseline)
    fixture_edits = [e for e in edits if e[0] == case.get('fixture_path')]
    pc.apply_edits(baseline, fixture_edits)
    shutil.copytree(original, reference)
    pc.apply_edits(reference, edits)
    shutil.copytree(baseline, start)
    shutil.copyfile(reference/'pom.xml', start/'pom.xml')
    policy = pc.make_policy(start)
    allowed, reason, changed = pc.workspace_policy(reference, policy)
    if not allowed or len(changed) != case['reference_production_files']:
        raise ValueError('Reference is not a production-source-only change from scaffold: '+reason)
    if set(pc.tree_hashes(original)) != set(pc.tree_hashes(reference)):
        raise ValueError('Reference adds/deletes source files')
    # Ensure fixture is the ONLY modification to Java 8 baseline.
    base_hashes, old_hashes = pc.tree_hashes(baseline), pc.tree_hashes(original)
    fixture_changed = sorted(k for k in old_hashes if old_hashes[k] != base_hashes[k])
    if fixture_changed != ([case['fixture_path']] if case.get('fixture_path') else []):
        raise ValueError('Unexpected Java 8 fixture edits')
    _write(work/'source.json', source_receipt)
    _write(work/'policy.json', policy)
    snapshots = {}
    for name in ('original','baseline','start','reference'):
        raw_zip, files = q.snapshot(work/name)
        if files != pc.tree_hashes(work/name):
            raise ValueError('Snapshot inventory mismatch')
        snapshots[name] = {'archive_sha256':pc.sha256(raw_zip), 'files_sha256':pc.fingerprint(files)}
    # Reference contents, trace and policy remain local. No human attestation
    # is generated; the only human execution approval is recorded separately.
    saved = {'task_id':case['task_id'], 'case_fingerprint':pc.fingerprint(case),
             'commit':case['commit'], 'reference_trace_sha256':pc.sha256(raw),
             'reference_trace_blob':case['trace_blob'], 'fixture_changed':fixture_changed,
             'reference_production_change_count':len(changed),
             'snapshots':snapshots, 'policy_sha256':pc.sha256((work/'policy.json').read_bytes()),
             'source_receipt_sha256':pc.sha256((work/'source.json').read_bytes())}
    _write(record, saved)
    return saved


def _verify_preparation(work, case, saved):
    q = _q()
    if saved['task_id'] != case['task_id'] or saved['commit'] != case['commit'] or saved['case_fingerprint'] != pc.fingerprint(case):
        raise ValueError('Preparation case identity changed')
    for name in ('original','baseline','start','reference'):
        archive, files = q.snapshot(work/name)
        if (files != pc.tree_hashes(work/name) or saved['snapshots'][name] != {'archive_sha256':pc.sha256(archive),'files_sha256':pc.fingerprint(files)}):
            raise ValueError('Prepared snapshot changed: '+name)
    if pc.sha256((work/'policy.json').read_bytes()) != saved['policy_sha256'] or pc.sha256((work/'source.json').read_bytes()) != saved['source_receipt_sha256']:
        raise ValueError('Preparation evidence changed')
    if _read(work/'policy.json') != pc.make_policy(work/'start'):
        raise ValueError('Prepared policy changed')
    if not pc.workspace_policy(work/'reference', _read(work/'policy.json'))[0]:
        raise ValueError('Prepared reference violates policy')


def _approval(config):
    if config.mode not in {'inspect','prepare','offline','acquire'}:
        raise ValueError('Unknown mode')
    if not isinstance(config.attempt,str) or not config.attempt.startswith('r') or not config.attempt[1:].isdigit() or len(config.attempt)>8:
        raise ValueError('Use r1, r2, ... attempt labels')
    if config.mode in {'offline','acquire'} and (config.approved_isolated_host is not True or not config.approval_note.strip()):
        raise ValueError('Approve the actual isolated execution host and provide a real note before builds')
    if config.mode == 'acquire' and (config.approved_restricted_egress is not True or config.acquisition_network in ('','bridge','host','none','default')):
        raise ValueError('Acquisition requires an approved externally enforced Maven-Central-only network, not an ordinary Docker network')


def _ensure_base(config, discovery):
    q = _q()
    base = discovery['base_image']
    if not base:
        raise ValueError('Notebook 18 deployment image not found; recover its trusted digest')
    if not discovery['docker_cli_present']:
        raise ValueError('Docker CLI not available on this execution host')
    docker = q.command(['docker','info','--format','{{.OSType}}/{{.Architecture}}'],timeout=60).decode().strip()
    if docker not in ('linux/amd64','linux/x86_64'):
        raise ValueError('Require Docker Linux/amd64 execution')
    try:
        info = q.image_info(base)
    except (RuntimeError, OSError, subprocess.SubprocessError):
        if config.allow_pull is not True:
            raise ValueError('Trusted image not local; authorize pull or pull the discovered digest on the trusted host') from None
        q.command(['docker','pull','--platform','linux/amd64',base],timeout=900)
        info = q.image_info(base)
    if info.get('Os')!='linux' or info.get('Architecture')!='amd64' or base not in (info.get('RepoDigests') or []):
        raise ValueError('Trusted image digest/platform did not match')
    if config.mode=='acquire':
        q.command(['docker','network','inspect',config.acquisition_network],timeout=30)
        # Existence check only. Approval must come from the actual external
        # network boundary owner. This is not an automated firewall verification.
    return base


def _inventory(image):
    q = _q()
    code = """import hashlib,json,pathlib
root=pathlib.Path('/opt/m2')
result={}
for p in sorted(root.rglob('*')):
    if p.is_symlink():raise ValueError('Cache symlink')
    if p.is_file():result[p.relative_to(root).as_posix()]=hashlib.sha256(p.read_bytes()).hexdigest()
print(json.dumps(result))
"""
    data = json.loads(q.command(['docker','run','--rm',*q.docker_limits('none'),'--entrypoint','python3',image,'-I','-c',code],timeout=300))
    if not isinstance(data,dict) or not any(k.endswith('.jar') for k in data):
        raise ValueError('Dependency inventory empty')
    for p in data: pc.safe_relative(p)
    return data


def _seed(config, work, run, base):
    """Acquire dependencies with original and private target in one disposable seed.

    The final image contains only dependency cache and existing worker. A seed
    result is NOT acceptance evidence. Offline replay is always mandatory.
    """
    q = _q(); root = Path(config.root).resolve()
    with tempfile.TemporaryDirectory(prefix='nb21-build-') as tmp:
        temp = Path(tmp); context = temp/'executor'; context.mkdir()
        shutil.copyfile(root/'infra/qualification/offline.py', context/'offline.py')
        tag = 'nb21-executor:'+uuid.uuid4().hex[:12]
        if config.mode == 'offline':
            dockerfile = context/'Dockerfile'
            shutil.copyfile(root/'infra/benchmark-pilot/Dockerfile.cached', dockerfile)
            image = q.docker_build(context,dockerfile,base,tag)
            catalog = _inventory(image)
            _write(run/'acquisition.json', {'mode':'existing_cache_only','status':'NOT_NEEDED','network':'none'})
        else:
            seed_context = temp/'seed'; seed_context.mkdir()
            seed_dockerfile = seed_context/'Dockerfile'
            shutil.copyfile(root/'infra/qualification/Dockerfile.seed',seed_dockerfile)
            shutil.copyfile(root/'infra/benchmark-pilot/seed.py',seed_context/'seed.py')
            seed_tag = 'nb21-seed:'+uuid.uuid4().hex[:12]
            name = 'nb21-seed-'+uuid.uuid4().hex[:12]
            try:
                seed_id = q.docker_build(seed_context,seed_dockerfile,base,seed_tag)
                builds = []
                for folder, java in [('original',8),('reference',17)]:
                    raw, files = q.snapshot(work/folder)
                    builds.append({'archive':base64.b64encode(raw).decode(), 'archive_sha256':pc.sha256(raw), 'file_hashes':files,'java':java})
                q.command(['docker','create','-i','--name',name,*q.docker_limits(config.acquisition_network),seed_id],timeout=60)
                payload = (json.dumps({'builds':builds},separators=(',',':'))+'\n').encode()
                logs = json.loads(q.command(['docker','start','-ai',name],input_bytes=payload,timeout=900))
                valid = (len(logs)==2 and all(r.get('java')==b['java'] and r.get('archive_sha256')==b['archive_sha256'] and r.get('exit_code')==0 and r.get('timed_out') is False for r,b in zip(logs,builds)))
                _write(run/'acquisition.json',{'mode':'restricted_acquisition','status':'PASS' if valid else 'ERROR','runs':logs})
                if not valid:
                    raise ValueError('Original or reference dependency acquisition failed; inspect acquisition.json')
                with tempfile.TemporaryFile() as cache_tar:
                    p = subprocess.run(['docker','cp',name+':/work/m2','-'],stdout=cache_tar,stderr=subprocess.PIPE,timeout=300)
                    if p.returncode or cache_tar.tell()>1_100_000_000:
                        raise ValueError('Dependency cache export failed or exceeds bound')
                    cache_tar.seek(0)
                    catalog = q.extract_cache_tar(cache_tar,context/'m2')
            finally:
                for args in [['docker','rm','-f',name],['docker','image','rm',seed_tag]]:
                    try: subprocess.run(args,capture_output=True,timeout=60)
                    except (OSError,subprocess.SubprocessError): pass
            dockerfile = context/'Dockerfile'
            shutil.copyfile(root/'infra/qualification/Dockerfile.executor',dockerfile)
            image = q.docker_build(context,dockerfile,base,tag)
        q.verify_image_catalog(image,catalog)
        _write(run/'dependency-catalog.json',{'files':catalog,'catalog_sha256':pc.fingerprint(catalog),'scope':'resolved artifact inventory; not provenance or malware attestation'})
        receipt = {'base_image':base,'image_id':image,'tag':tag,'catalog_sha256':pc.fingerprint(catalog),'platform':'linux/amd64','cache_verified':True}
        _write(run/'image.json',receipt)
        return receipt


def _controls(q, work, run, baseline, reference):
    policy = _read(work/'policy.json')
    protected = next(k for k in policy['original_files'] if k.startswith('src/test/'))
    with tempfile.TemporaryDirectory() as tmp:
        w = Path(tmp)/'candidate'; shutil.copytree(work/'start',w)
        p = w/pc.safe_relative(protected)
        p.write_bytes(p.read_bytes()+b'\n')
        protected_rejected = not pc.workspace_policy(w,policy)[0]
    with tempfile.TemporaryDirectory() as tmp:
        w = Path(tmp)/'candidate'; shutil.copytree(work/'start',w)
        p = w/'pom.xml'; p.write_bytes(p.read_bytes()+b'\n')
        pom_rejected = not pc.workspace_policy(w,policy)[0]
    missing_tests = deepcopy(reference); missing_tests['test_report']['identities']={}
    missing_classes = deepcopy(reference); missing_classes['class_versions']={}
    return {'protected_test_rejected':protected_rejected,'protected_pom_rejected':pom_rejected,
            'reference_policy_pass':pc.workspace_policy(work/'reference',policy)[0],
            'missing_test_evidence_rejected':pc.acceptance_gate(missing_tests,baseline)['status']=='FAIL',
            'missing_class_evidence_rejected':pc.acceptance_gate(missing_classes,baseline)['status']=='FAIL',
            'wrong_bytecode_rejected':q.replay(run/'original-java8',17)['reason']=='wrong_bytecode_version'}


def _execute(config, case, work, prep, run, base):
    q = _q()
    run.mkdir(parents=True,exist_ok=False)
    _write(run/'intent.json', {'task_id':case['task_id'],'commit':case['commit'],
        'preparation_sha256':pc.sha256((work/'preparation.json').read_bytes()), 'base_image':base,
        'mode':config.mode,'acquisition_network':config.acquisition_network if config.mode=='acquire' else 'none',
        'operator_note':config.approval_note,'approved_isolated_host':config.approved_isolated_host,
        'approved_restricted_egress':config.approved_restricted_egress if config.mode=='acquire' else False})
    try:
        image = _seed(config,work,run,base)['image_id']
        print('  Java 8 original baseline',flush=True)
        original = q.offline_build(work/'original',image,8,run/'original-java8')
        if original.get('status')!='PASS':
            return _complete(run,'BLOCKED','original_java8_'+str(original.get('reason')))
        # The baseline before and after the test-helper adjustment must agree.
        if case.get('fixture_path'):
            print('  Java 8 adapted baseline',flush=True)
            baseline = q.offline_build(work/'baseline',image,8,run/'baseline-java8')
            if not pc.same_baseline(original,baseline):
                return _complete(run,'BLOCKED','fixture_changed_java8_baseline')
        else:
            baseline = original
        print('  Java 17 private reference',flush=True)
        reference = pc.acceptance_gate(q.offline_build(work/'reference',image,17,run/'reference-java17'),baseline)
        if reference['status']!='PASS':
            return _complete(run,'BLOCKED','reference_java17_'+reference['reason'])
        print('  Java 17 unmodified production code (must fail)',flush=True)
        start = pc.acceptance_gate(q.offline_build(work/'start',image,17,run/'start-java17'),baseline)
        if not pc.source_challenge(start):
            return _complete(run,'BLOCKED','source_challenge_not_demonstrated_'+str(start.get('reason')))
        controls = _controls(q,work,run,baseline,reference)
        if not all(controls.values()):
            return _complete(run,'BLOCKED','acceptance_controls_failed',controls=controls)
        return _complete(run,'READY','offline_reference_and_source_challenge_verified',
                         tests=baseline['test_report']['tests'],classes=len(baseline['class_versions']),controls=controls)
    except (OSError,ValueError,RuntimeError,KeyError,TypeError,subprocess.SubprocessError) as exc:
        return _complete(run,'BLOCKED','execution_error',detail=str(exc)[:1000],error_type=type(exc).__name__)


def _complete(run,status,reason,**extra):
    summary = {'status':status,'reason':reason,**extra}
    _write(run/'summary.json',summary)
    return summary


def _verified_row(root, case, work, prep, run):
    """Replay all acceptance evidence; do not trust summary alone."""
    q = _q()
    _verify_preparation(work,case,prep)
    summary = _read(run/'summary.json')
    if summary['status']!='READY':
        raise ValueError('Execution is not ready')
    intent, image, catalog = (_read(run/n) for n in ('intent.json','image.json','dependency-catalog.json'))
    if intent['task_id']!=case['task_id'] or intent['commit']!=case['commit'] or intent['preparation_sha256']!=pc.sha256((work/'preparation.json').read_bytes()):
        raise ValueError('Execution lineage changed')
    if not intent.get('approved_isolated_host') or not intent.get('operator_note') or (intent['mode']=='acquire' and not intent.get('approved_restricted_egress')):
        raise ValueError('Execution authorization record missing')
    if image['base_image']!=intent['base_image'] or image['catalog_sha256']!=catalog['catalog_sha256'] or pc.fingerprint(catalog['files'])!=catalog['catalog_sha256'] or image.get('cache_verified') is not True:
        raise ValueError('Execution image/cache lineage changed')
    checks = [('original-java8','original',8),('start-java17','start',17),('reference-java17','reference',17)]
    if case.get('fixture_path'): checks.append(('baseline-java8','baseline',8))
    verdicts = {}
    for label, folder, java in checks:
        raw, files = q.snapshot(work/folder)
        snap, remote = _read(run/label/'snapshot.json'), _read(run/label/'remote.json')
        if snap['archive_sha256']!=pc.sha256(raw) or snap['file_hashes']!=files or remote['image_id']!=image['image_id'] or remote['java']!=java:
            raise ValueError('Execution snapshot/image mismatch: '+label)
        verdicts[label] = q.replay(run/label,java)
    original = verdicts['original-java8']
    baseline = verdicts.get('baseline-java8',original)
    if not pc.same_baseline(original,baseline):
        raise ValueError('Original/adapted Java 8 baseline failed')
    target = pc.acceptance_gate(verdicts['reference-java17'],baseline)
    start = pc.acceptance_gate(verdicts['start-java17'],baseline)
    if target['status']!='PASS' or not pc.source_challenge(start):
        raise ValueError('Reference or source challenge replay failed')
    controls = _controls(q,work,run,baseline,target)
    if not all(controls.values()) or controls != summary['controls']:
        raise ValueError('Acceptance controls changed')
    evidence_paths = [work/'preparation.json',work/'source.json',work/'policy.json',run/'summary.json',run/'intent.json',run/'image.json',run/'dependency-catalog.json',run/'acquisition.json']
    for label, _, _ in checks:
        evidence_paths += [run/label/n for n in ('remote.json','snapshot.json','candidate.zip','verdict.json')]
    return {'task_id':case['task_id'],'repo':case['repo'],'commit':case['commit'],'role':case['role'],
            'objective':case['objective'],'source_java':8,'target_java':17,
            'task_kind':'source_migration_with_fixed_java17_build_scaffold',
            'start_path':_rel(root,work/'start'),'policy_path':_rel(root,work/'policy.json'),
            'prepared_path':_rel(root,work),'execution_path':_rel(root,run),
            'image_id':image['image_id'],'base_image':image['base_image'],
            'baseline_tests':baseline['test_report']['tests'],'baseline_classes':len(baseline['class_versions']),
            'start_sha256':prep['snapshots']['start']['archive_sha256'],
            'evidence':{_rel(root,p):pc.sha256(p.read_bytes()) for p in evidence_paths},
            'status':'READY','verification_scope':'local Docker Linux/amd64; mvn package; test identities and class paths; not Azure parity'}


def _ready_runs(case_root):
    if not case_root.exists(): return []
    paths = [p for p in case_root.iterdir() if p.is_dir() and p.name.startswith('r') and (p/'summary.json').is_file()]
    return sorted(paths,key=lambda p:p.name)


def _reuse(root, case, work, prep):
    """Any verified successful attempt is reused even when a new retry label is set."""
    q = _q()
    for run in _ready_runs(_state(root)/case['task_id']):
        if _read(run/'summary.json')['status']!='READY': continue
        row = _verified_row(root,case,work,prep,run)
        # Verify local image remains available; never silently substitute a tag.
        info = q.image_info(row['image_id'])
        if info['Id']!=row['image_id']:
            raise ValueError('Previously verified local image is missing or changed')
        return row
    return None


def _manifest(root, spec, rows):
    if not rows: return None
    calibration = dict(spec['calibration'])
    if (root/calibration['manifest']).is_file():
        calibration['manifest_sha256']=pc.sha256((root/calibration['manifest']).read_bytes())
    doc = {'schema':'nb21-exploratory-benchmark-v1','spec_sha256':pc.fingerprint(spec),
           'status':'READY' if len(rows)==len(spec['cases']) else 'PARTIAL',
           'claim':'exploratory, curated source-migration pilot; not a representative golden dataset',
           'cases':sorted(rows,key=lambda r:r['task_id']),'calibration':calibration}
    doc['fingerprint'] = pc.fingerprint(doc)
    path = _state(root)/'manifests'/('pilot-'+doc['fingerprint'][:16]+'.json')
    _write(path,doc)
    # An explicitly allowlisted agent-visible projection. Keep the private
    # manifest, source/reference paths and evaluation receipts off the agent.
    projection = path.with_suffix('.jsonl')
    rows = [{k:r[k] for k in ('task_id','repo','commit','objective','source_java','target_java')} |
            {'allowed_modifications':'Existing production Java files only; POM and tests immutable.',
             'dataset_fingerprint':doc['fingerprint']} for r in doc['cases']]
    raw = ''.join(json.dumps(r,sort_keys=True,separators=(',',':'))+'\n' for r in rows).encode()
    if projection.exists():
        if projection.read_bytes()!=raw: raise ValueError('Agent-visible projection changed')
    else:
        with projection.open('xb') as f: f.write(raw)
    return _rel(root,path)


def run(config):
    """One batch entry point. Inspect/prepare are side-effect-bounded; builds are opt-in.

    Only two fixed cases, no model calls, no reserve expansion, no automatic
    retries. A prior READY run is replayed and reused. Failed runs are immutable.
    """
    _approval(config)
    root = Path(config.root).resolve(); spec = _spec(root); discovery = _discover(config,spec)
    out = {'mode':config.mode,'infrastructure':discovery,'cases':[], 'manifest':None}
    if config.mode=='inspect':
        for case in spec['cases']:
            out['cases'].append({'task_id':case['task_id'],'repo':case['repo'],'commit':case['commit'],
                                 'upstream_tests':case['metadata_tests'],'prepared':(_state(root)/case['task_id']/'p1/preparation.json').is_file(),
                                 'attempts':[{'label':p.name,**_read(p/'summary.json')} for p in _ready_runs(_state(root)/case['task_id'])]})
        out['status']='INSPECTED'
        return out
    if config.mode in ('offline','acquire'):
        try: base = _ensure_base(config,discovery)
        except (ValueError,RuntimeError,OSError,subprocess.SubprocessError) as exc:
            out.update(status='BLOCKED',reason=str(exc)[:1000]); return out
    else: base = None
    state = _state(root); state.mkdir(parents=True,exist_ok=True)
    lock = state/'pipeline.lock'
    try:
        with lock.open('x',encoding='utf-8') as f: f.write(str(os.getpid()))
    except FileExistsError:
        out.update(status='BLOCKED',reason='Pipeline lock exists. Confirm no run is active before removing a stale lock.'); return out
    ready = []
    try:
        for case in spec['cases']:
            print(case['task_id'],case['repo'],flush=True)
            try:
                work, prep = _prepare(root,spec,case)
                if config.mode=='prepare':
                    out['cases'].append({'task_id':case['task_id'],'status':'PREPARED','reference_production_files':prep['reference_production_change_count']}); continue
                old = _reuse(root,case,work,prep)
                if old:
                    ready.append(old); out['cases'].append({'task_id':case['task_id'],'status':'READY','reason':'reused_verified_attempt','tests':old['baseline_tests']}); continue
                attempt = state/case['task_id']/(config.attempt+'-'+config.mode)
                if (attempt/'summary.json').exists():
                    summary = _read(attempt/'summary.json')
                elif attempt.exists():
                    summary = {'status':'BLOCKED','reason':'incomplete_attempt_preserved_use_new_label'}
                else:
                    summary = _execute(config,case,work,prep,attempt,base)
                if summary['status']=='READY':
                    ready.append(_verified_row(root,case,work,prep,attempt))
                out['cases'].append({'task_id':case['task_id'],**summary})
            except (ValueError,RuntimeError,OSError,KeyError,TypeError,subprocess.SubprocessError) as exc:
                out['cases'].append({'task_id':case['task_id'],'status':'BLOCKED','reason':str(exc)[:1000],'error_type':type(exc).__name__})
            print(' ',out['cases'][-1]['status'],out['cases'][-1].get('reason',''),flush=True)
        out['manifest'] = _manifest(root,spec,ready)
        out['agent_inputs'] = str(Path(out['manifest']).with_suffix('.jsonl').as_posix()) if out['manifest'] else None
        out['status'] = ('PREPARED' if all(r['status']=='PREPARED' for r in out['cases']) else 'PARTIAL_PREPARATION') if config.mode=='prepare' else ('READY' if len(ready)==len(spec['cases']) else 'PARTIAL' if ready else 'BLOCKED')
        out['ready_comparison_cases'] = len(ready)
        _write(state/'reports'/('report-'+pc.fingerprint(out)[:16]+'.json'),out)
        return out
    finally:
        lock.unlink(missing_ok=True)


def load_case(root, manifest_path, task_id):
    """Notebook 22–25 private loader. Only agent_input and a fresh workspace go to agents."""
    root = Path(root).resolve(); path = Path(manifest_path)
    if not path.is_absolute(): path = root/path
    doc = _read(path)
    if doc.get('schema')!='nb21-exploratory-benchmark-v1' or doc.get('fingerprint')!=pc.fingerprint({k:v for k,v in doc.items() if k!='fingerprint'}):
        raise ValueError('Pilot manifest fingerprint mismatch')
    spec = _spec(root)
    if doc['spec_sha256']!=pc.fingerprint(spec): raise ValueError('Pilot spec changed')
    case = next(c for c in spec['cases'] if c['task_id']==task_id)
    row = next(r for r in doc['cases'] if r['task_id']==task_id)
    for name,h in row['evidence'].items():
        if pc.sha256(_resolve(root,name).read_bytes())!=h: raise ValueError('Evidence changed: '+name)
    work, attempt = _resolve(root,row['prepared_path']),_resolve(root,row['execution_path'])
    rebuilt = _verified_row(root,case,work,_read(work/'preparation.json'),attempt)
    if rebuilt!=row: raise ValueError('Pilot record not reproducible')
    q = _q()
    baseline = q.replay(attempt/('baseline-java8' if case.get('fixture_path') else 'original-java8'),8)
    policy = _read(work/'policy.json')
    # Never pass this entire returned dictionary into a model or agent context.
    return {'agent_input':{'task_id':task_id,'repo':case['repo'],'commit':case['commit'],'objective':case['objective'],
        'allowed_modifications':'Only existing src/main/java/*.java recursively. POM, tests, resources and all other files are immutable.'},
        'source_directory':work/'start','image_id':row['image_id'],'policy':policy,'baseline':baseline,
        'readable':set(policy['original_files']),'writable':set(policy['writable'])}


def fresh_workspace(loaded, destination):
    """Destination must be a new directory outside the harness/private evidence tree.
    The actual agent must be sandboxed/permission-scoped to this directory.
    """
    destination = Path(destination).resolve(); source = Path(loaded['source_directory']).resolve()
    # Require an external workspace directory, not merely a sibling of reference.
    harness_root = source.parents[4] # root/artifacts/q21/task/p1/start
    if destination.is_relative_to(harness_root):
        raise ValueError('Create the agent workspace outside the harness repository')
    if pc.tree_hashes(source)!=loaded['policy']['original_files']:
        raise ValueError('Agent starting snapshot changed')
    shutil.copytree(source,destination)
    return destination


def evaluate_candidate(loaded, workspace, evidence_dir):
    """No model or self-reported success can override the final gate."""
    q = _q()
    allowed, reason, changed = pc.workspace_policy(workspace,loaded['policy'])
    if not allowed:
        result={'status':'FAIL','reason':reason,'changed':changed}
        _write(Path(evidence_dir)/'policy-verdict.json',result)
        return result
    result=pc.acceptance_gate(q.offline_build(workspace,loaded['image_id'],17,Path(evidence_dir)/'build'),loaded['baseline'])
    result['changed']=changed
    _write(Path(evidence_dir)/'acceptance.json',result)
    return result
