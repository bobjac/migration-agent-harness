"""Historical import: do not modify evidence, extract candidate ZIPs or rerun agents."""
import difflib
import io
import re
import subprocess
import tempfile
import zipfile
from pathlib import Path, PurePosixPath
from .core import (COMMIT,PATCH,digest,fingerprint,read,hex64,acceptance_from_evidence,failure_category)


def archive_files(raw):
    """Read bounded regular entries into memory. Never extract an archive."""
    if len(raw)>5_000_000:raise ValueError('Archive too large')
    result={}; seen=set(); total=0
    with zipfile.ZipFile(io.BytesIO(raw)) as z:
        if len(z.infolist())>1000:raise ValueError('Too many archive entries')
        for info in z.infolist():
            name=info.orig_filename
            p=PurePosixPath(name)
            if (not name or '\\' in name or '\x00' in name or ':' in name or p.is_absolute() or '..' in p.parts or '.' in p.parts or name.rstrip('/')!=p.as_posix() or any(x in ('.git','target') for x in p.parts) or (info.external_attr>>16)&0o170000 not in (0,0o100000,0o040000)):
                raise ValueError('Unsafe archive entry')
            if info.is_dir():continue
            if name.casefold() in seen:raise ValueError('Duplicate archive entry')
            seen.add(name.casefold()); total+=info.file_size
            if total>10_000_000:raise ValueError('Expanded archive too large')
            result[name]=z.read(info)
    return result


def source_files(cache):
    """Read pinned local Git source; no checkout, no fetch, no execution."""
    cache=Path(cache)
    actual=subprocess.run(['git','-C',str(cache),'rev-parse',COMMIT+'^{commit}'],check=True,capture_output=True,timeout=30).stdout.decode().strip()
    if actual!=COMMIT:raise ValueError('Source commit mismatch')
    raw=subprocess.run(['git','-C',str(cache),'archive','--format=zip',COMMIT],check=True,capture_output=True,timeout=60).stdout
    return archive_files(raw)


def changed_diff(base, candidate):
    changed=sorted(k for k in base.keys()|candidate.keys() if base.get(k)!=candidate.get(k))
    if not changed or set(base)!=set(candidate):raise ValueError('Unexpected source file set or no changes')
    if any(k!='pom.xml' and not(k.startswith('src/main/java/') and k.endswith('.java')) for k in changed):raise ValueError('Protected file changed')
    text=''.join(''.join(difflib.unified_diff(base[k].decode('utf-8').splitlines(keepends=True),candidate[k].decode('utf-8').splitlines(keepends=True),fromfile='a/'+k,tofile='b/'+k)) for k in changed)
    if len(text)>45000:raise ValueError('Diff too large for this calibration protocol; do not silently truncate')
    return changed,text


def checked_config(directory):
    c=read(directory/'config.json'); a=read(directory/'attempt.json')
    if a.get('config_hash')!=fingerprint(c):raise ValueError('Configuration fingerprint mismatch')
    return c,a


def replay_remote(folder, expected_hash, java, baseline=None):
    """Reparse saved remote JSON with the existing evaluator, in a new temp dir."""
    from migration_agent_harness.controlled.repository import interpret, acceptance_gate
    folder=Path(folder)
    out=read(folder/'remote.json')
    if out.get('archive_sha256')!=expected_hash:
        raise ValueError('Remote snapshot identity mismatch')
    with tempfile.TemporaryDirectory(prefix='mb20-replay-') as tmp:
        result=interpret(out,java,Path(tmp),[])
        return acceptance_gate(result,baseline) if baseline is not None else result


def load_baseline(root):
    root=Path(root); task='mb-java-001'
    old=root/'artifacts/repository-migration'/task/'runs/repo-native-v2-209e9c2fb83a'
    az=root/'artifacts/azure-remote'/task/'runs/az-b546707ef31c'
    oldc=read(old/'config.json'); cfg=read(az/'config.json'); summary=read(az/'azure-reevaluation-summary.json')
    if fingerprint(oldc)[:12]!='209e9c2fb83a' or fingerprint(cfg)!=summary['config_hash'] or fingerprint(cfg)[:12]!='b546707ef31c':raise ValueError('Historical run mismatch')
    if cfg['task']['base_commit']!=COMMIT or cfg['patch_sha256']!=PATCH:raise ValueError('Task/patch mismatch')
    rows={}
    for label,status in [('baseline','PASS'),('positive','PASS'),('negative','FAIL'),('copilot-saved','PASS')]:
        p=az/'reevaluation/AZURE_SESSION'/f'{label}.json'; r=read(p)
        if (r['problem_id'],r['phase'],r['arm'],r['config_hash'],r['acceptance'])!=(label,'reevaluation','AZURE_SESSION',fingerprint(cfg),status) or r['archive_sha256']!=cfg['archive_fingerprints'][label]:raise ValueError('Control mismatch')
        rows[label]=r
    b=rows['baseline']['repository_verdict']
    for label,r in rows.items():
        folder=(az/r['evidence']).resolve()
        if not folder.is_relative_to(az.resolve()):raise ValueError('Evidence path outside run')
        replay=replay_remote(folder,r['archive_sha256'],8 if label=='baseline' else 17,None if label=='baseline' else b)
        if replay['status']!=r['acceptance'] or replay.get('reason')!=r['repository_verdict'].get('reason'):
            raise ValueError('Raw historical evidence disagrees with recorded verdict')
        if replay['status']=='PASS' and any(replay[k]!=r['repository_verdict'][k] for k in ('test_report','class_versions')):
            raise ValueError('Raw historical test or class evidence mismatch')
    if b['test_report']['tests']!=83 or b['test_report']['identities']!=oldc['baseline_test_identities'] or any(b['test_report'][k]!=0 for k in ('failures','errors','skipped')) or not b['class_versions'] or set(b['class_versions'].values())!={52}:raise ValueError('Baseline mismatch')
    if rows['negative']['repository_verdict']['reason']!='wrong_bytecode_version' or not summary['controls_passed']:raise ValueError('Negative control mismatch')
    if any(acceptance_from_evidence(rows[k]['repository_verdict'],b)!='PASS' for k in ('positive','copilot-saved')):raise ValueError('Positive control mismatch')
    return old,az,oldc,cfg,b,rows


def normalized(directory, baseline, source_hash, mode):
    c,a=checked_config(directory)
    if mode=='controlled':
        meta=c['metadata']; model=c['profile']['deployment']; exp_mode=c['mode']
        if meta['task']!='mb-java-001' or meta['source_commit']!=COMMIT or meta['source_hash']!=source_hash or exp_mode!=('recovery' if c.get('parent') else 'fresh') or a.get('mode')!=exp_mode:raise ValueError('Controlled lineage mismatch')
    else:
        if c['task']!='mb-java-001' or c['source_hash']!=source_hash:raise ValueError('Native lineage mismatch')
        model=c['model'];exp_mode='fresh'
    verdict=a['repository_verdict']; status=a['acceptance']
    if status!=verdict['status']:raise ValueError('Attempt/verdict mismatch')
    replay=acceptance_from_evidence(verdict,baseline)
    fp=None; diff_ready=False
    if status=='PASS':
        p=directory/'final-candidate.zip'; manifest=read(directory/'final-candidate.json'); fp=digest(p.read_bytes()); independent=read(directory/'independent-final/snapshot.json')
        if not (fp==manifest['archive_sha256']==independent['archive_sha256']==verdict['archive_sha256']):raise ValueError('Candidate/final evidence mismatch')
        if replay!='PASS':raise ValueError('Saved PASS does not satisfy replay gate')
        reparsed=replay_remote(directory/'independent-final',fp,17,baseline)
        if reparsed['status']!='PASS' or any(reparsed[k]!=verdict[k] for k in ('test_report','class_versions')):
            raise ValueError('Independent raw evidence differs from recorded PASS')
        diff_ready=True
    u=a.get('usage',{}); t=a.get('trace',{}); calls=t.get('calls',[])
    return dict(attempt_id=directory.name,task_id='mb-java-001',model=model,harness=mode,mode=exp_mode,acceptance=status,replay_acceptance=replay,reason=verdict.get('reason'),failure_category=failure_category(status,verdict.get('reason'),t,calls,verdict.get('controller_stop')),config_hash=a['config_hash'],attempt_sha256=digest((directory/'attempt.json').read_bytes()),candidate_sha256=fp,trace_id=a.get('trace_id'),elapsed_seconds=a.get('elapsed_seconds'),agent_seconds=a.get('agent_seconds'),input_tokens=u.get('input_tokens'),output_tokens=u.get('output_tokens'),cache_read_tokens=u.get('reported_cache_read_tokens'),cache_write_tokens=u.get('reported_cache_write_tokens'),observed_usage_events=t.get('model_invocations'),remote_build_count_basis='recorded_v2_counter' if mode=='controlled' and c.get('policy_diagnostics_revision')=='v2' else 'trace_inference_not_independent_billing',remote_development_builds=(a.get('checks') if mode=='controlled' and c.get('policy_diagnostics_revision')=='v2' else sum(x.get('remote_build_executed') is True for x in calls) if any('remote_build_executed' in x for x in calls) else sum(x.get('status') in ('PASS','FAIL') and x.get('reason')!='workspace_policy' for x in calls) if calls and all(x.get('status') in ('PASS','FAIL') for x in calls) else None),policy_rejections=a.get('policy_rejections',sum(x.get('reason')=='workspace_policy' for x in calls)),agent_turns=a.get('agent_turns'),continuations=max(0,a['agent_turns']-1) if type(a.get('agent_turns')) is int else None,first_reported_input_tokens=t['usage'][0].get('input_tokens') if t.get('usage') else None,last_reported_input_tokens=t['usage'][-1].get('input_tokens') if t.get('usage') else None,all_in_cost_usd=None,billed_model_usd=None,quality_review_ready=diff_ready)


def collect(root):
    """Load known historical cohorts only. Explicit missing/mismatch ledger."""
    root=Path(root); old,az,oldc,cfg,baseline,controls=load_baseline(root)
    obs=root/'artifacts/observability/mb-java-001'; ctl=root/'artifacts/controlled-execution/mb-java-001'
    attempts=[]; errors=[]; paths={}
    for directory,mode in [(obs/'copilot-remote-v6-opus55','native'),(ctl/'19b-recovery-gpt52-v1','controlled'),(ctl/'19b-recovery-gpt52-v2','controlled'),(ctl/'19b-fresh-opus55-v2','controlled')]:
        try:
            row=normalized(directory,baseline,oldc['source_hash'],mode);attempts.append(row);paths[row['attempt_id']]=directory
        except (OSError,ValueError,KeyError,TypeError) as exc:
            errors.append({'attempt_id':directory.name,'reason':str(exc)[:300]})
    # Separate saved-candidate reevaluation; not an additional migration attempt.
    original=old/'evidence/72a9354cd8de4559a995cedb19477d1f'; patch=original/'candidate.patch'
    if digest(patch.read_bytes())!=PATCH:raise ValueError('Saved patch mismatch')
    a=read(original/'attempt.json')
    if a['acceptance']!='ERROR':raise ValueError('Original ERROR was not preserved')
    reeval=controls['copilot-saved']
    historical=dict(attempt_id=old.name,task_id='mb-java-001',model=oldc['model'],harness='native_local',mode='fresh',acceptance='ERROR',reevaluation_acceptance='PASS',reevaluation_id=az.name,reason=a['repository_verdict']['reason'],candidate_sha256=reeval['archive_sha256'],patch_sha256=PATCH,agent_seconds=a['agent_seconds'],reevaluation_seconds=reeval['elapsed_seconds'],observed_usage_events=a['trace']['model_invocations'],elapsed_seconds=None,all_in_cost_usd=None)
    return dict(attempts=attempts,errors=errors,historical=historical,baseline=baseline,paths=paths,old_config=oldc,patch_path=patch)


def review_rows(root, evidence, pom_policy):
    """Blind candidate IDs; actual source diff for B/C, pinned saved patch for A.
    Historical A binding is via original patch hash and NB18 receipt, not a
    newly reconstructed candidate. Review data stays local until explicit upload.
    """
    base=source_files(Path(root)/'artifacts/repository-migration/mb-java-001/source-cache')
    if fingerprint({k:digest(v) for k,v in base.items()})!=evidence['old_config']['source_hash']:raise ValueError('Pinned source fingerprint mismatch')
    task='Java 8 to 17 minimal migration; preserve behavior, original tests and protected POM settings.'
    records=[]; lineage={}
    def add(label,fp,diff,kind):
        cid='candidate-'+digest((fp+'nb20-review-v1').encode())[:16]
        if len(diff)>45000:raise ValueError('Diff exceeds reviewed limit')
        records.append(dict(candidate_id=cid,query=task,response=diff,acceptance='PASS',evidence_kind=kind))
        lineage[cid]={'attempt_id':label,'candidate_sha256':fp,'diff_sha256':digest(diff.encode())}
    add(evidence['historical']['attempt_id'],evidence['historical']['candidate_sha256'],evidence['patch_path'].read_text(encoding='utf-8'),'historical_patch_bound_by_receipt')
    for row in evidence['attempts']:
        if not row['quality_review_ready']:continue
        raw=(evidence['paths'][row['attempt_id']]/'final-candidate.zip').read_bytes()
        if digest(raw)!=row['candidate_sha256']:raise ValueError('Candidate changed since import')
        candidate=archive_files(raw)
        changed,diff=changed_diff(base,candidate)
        if not pom_policy(candidate['pom.xml'].decode(),base['pom.xml'].decode()):raise ValueError('Candidate POM policy mismatch')
        add(row['attempt_id'],row['candidate_sha256'],diff,'verified_candidate_diff')
    return sorted(records,key=lambda x:x['candidate_id']),lineage
