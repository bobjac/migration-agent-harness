"""Notebook 20: read-only evidence contracts, nomination and metrics."""
import hashlib
import json
import math
import re
from collections import Counter
from pathlib import Path

DATASET = 'AmazonScience/migration-bench-java-selected'
REVISION = '9ef0d9cefc1382fa5d639452a155b6137f55bbff'
EVALUATOR_REVISION = 'a022ab3c622deac52f9e8deb4c1111174615301a'
COMMIT = '70266516e1d8092d369e9453a17396a23c75551f'
PATCH = 'b7cc4dc259cd3d96f4e34a4293a8ee318630068ea10a8b03d950cfcbd5429446'


def canonical(x):
    return json.dumps(x, sort_keys=True, separators=(',', ':'), ensure_ascii=False, allow_nan=False)


def digest(raw):
    return hashlib.sha256(raw).hexdigest()


def fingerprint(x):
    return digest(canonical(x).encode())


def read(path):
    return json.loads(Path(path).read_text(encoding='utf-8-sig'))


def write_once(path, data):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    raw = (canonical(data)+'\n').encode()
    if path.exists():
        if path.read_bytes() != raw:
            raise ValueError('Existing immutable artifact differs; use a new version')
    else:
        with path.open('xb') as f:
            f.write(raw)
    return digest(raw)


def hex64(s):
    return isinstance(s, str) and bool(re.fullmatch('[0-9a-f]{64}', s))


def valid_number(x):
    return type(x) in (int, float) and math.isfinite(x) and x >= 0


def nominate(rows, per_band=4):
    """Metadata screening only. Freeze nominations before evaluating models.

    Select two development and two frozen nominees per size band, by stable hash.
    No model performance used. URI-differ is calibration-only. All other rows
    receive a recorded selection or exclusion reason.
    """
    if type(per_band) is not int or per_band < 2 or per_band % 2:
        raise ValueError('Use an even per_band >= 2')
    out, bands, seen = [], {b: [] for b in ('small','medium','large')}, set()
    for r in rows:
        repo, commit = r['repo'], r['base_commit']
        if not re.fullmatch(r'[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+', repo) or any(p in ('.','..') for p in repo.split('/')) or not re.fullmatch('[0-9a-f]{40}', commit):
            raise ValueError('Invalid repository identity')
        if repo.lower() in seen:
            raise ValueError('Duplicate repository: split by repository, not row')
        seen.add(repo.lower())
        loc, files, modules, tests, testfiles = (int(r[k]) for k in ('num_loc','num_java_files','num_pom_xml','num_test_cases','num_src_test_java_files'))
        license_name = r['license']
        band = 'small' if loc <= 1500 else 'medium' if loc <= 6000 else 'large'
        row = dict(task_id='mb20-'+fingerprint([repo,commit])[:16],repo=repo,commit=commit,loc=loc,java_files=files,modules=modules,metadata_tests=tests,test_files=testfiles,license=license_name,band=band,source_java=8,target_java=17,dataset=DATASET,dataset_revision=REVISION,evaluator_revision=EVALUATOR_REVISION,split=None,qualification='PENDING',reason=None)
        if repo.lower()=='yandex-qatools/uri-differ':
            row.update(task_id='mb-java-001',split='calibration',reason='previously_seen')
        elif license_name not in ('MIT','Apache2.0','Apache-2.0'):
            row.update(qualification='EXCLUDED',reason='license_review_required')
        elif modules != 1 or tests < 5 or testfiles < 1 or not 0 < loc <= 20000 or not 0 < files <= 200:
            row.update(qualification='EXCLUDED',reason='initial_single_module_size_test_screen')
        else:
            bands[band].append(row)
        out.append(row)
    for band, group in bands.items():
        ordered=sorted(group,key=lambda x:fingerprint(['nb20-v1',x['repo'].lower(),x['commit']]))
        for i,row in enumerate(ordered):
            if i<per_band:
                row.update(split='development' if i%2==0 else 'frozen',reason='metadata_nominee')
            else:
                row.update(split='reserve',reason='not_selected_in_stratum')
    return sorted(out,key=lambda x:x['task_id'])


def agent_input(task):
    """Explicit projection. Do not give runner the whole evaluator record."""
    return dict(task_id=task['task_id'],repo=task['repo'],commit=task['commit'],source_java=task['source_java'],target_java=task['target_java'],objective='Migrate to Java 17 with minimum changes; preserve behavior and tests.',allowed_modifications=task.get('allowed_modifications','Existing production files and reviewed build settings only; task-specific policy required.'))


def acceptance_from_evidence(verdict, baseline, expected_major=61):
    """Replay saved independent verdict data; never claim a new build occurred."""
    status=verdict.get('status')
    if status in ('FAIL','ERROR'):
        return status
    if status!='PASS':
        return 'INCONCLUSIVE'
    try:
        test, classes=verdict['test_report'], verdict['class_versions']
        original=baseline['test_report']
        identities=test['identities']
        if not identities or not all(type(v) is int and v>0 for v in identities.values()):
            return 'INCONCLUSIVE'
        if test['tests']!=sum(identities.values()) or test['tests']!=original['tests'] or identities!=original['identities']:
            return 'FAIL'
        if any(test[k]!=0 for k in ('failures','errors','skipped')) or verdict['exit_code']!=0:
            return 'FAIL'
        if not classes or set(classes.values())!={expected_major} or not set(baseline['class_versions'])<=set(classes):
            return 'FAIL'
        if verdict.get('reason')!='repository_acceptance_pass':
            return 'INCONCLUSIVE'
        return 'PASS'
    except (KeyError,TypeError,AttributeError):
        return 'INCONCLUSIVE'


def qualification(task, receipt):
    """Admit only reviewed task-specific environments with negative controls.
    A receipt is an assertion by a trusted qualification runner, not cryptographic
    proof that a build occurred. No URI-differ policy is applied to other repos.
    """
    if receipt is None:
        return 'PENDING','no_qualification_receipt'
    if receipt.get('task_id')!=task['task_id'] or receipt.get('commit')!=task['commit']:
        return 'EXCLUDED','receipt_identity_mismatch'
    required=('source_sha256','policy_sha256','dependency_catalog_sha256','baseline_evidence_sha256','negative_control_evidence_sha256','target_probe_evidence_sha256')
    if not all(hex64(receipt.get(k)) for k in required) or not re.fullmatch(r'[^@\s]+@sha256:[0-9a-f]{64}',str(receipt.get('image',''))):
        return 'PENDING','unpinned_environment_or_evidence'
    if receipt.get('source_baseline')!='PASS' or receipt.get('target_probe') not in ('PASS','FAIL'):
        return 'PENDING','baseline_or_target_probe_inconclusive'
    if receipt.get('target_probe')=='PASS' and receipt.get('target_already_compatible') is True:
        return 'EXCLUDED','already_target_compatible'
    if receipt.get('target_probe')!='FAIL' or receipt.get('target_failure_category') not in ('wrong_bytecode_version','functional_build_failure','target_platform_incompatibility'):
        return 'PENDING','target_failure_not_qualified'
    controls=receipt.get('controls',{})
    if not all(controls.get(k) is True for k in ('original_tests_preserved','baseline_identities_captured','required_classes_captured','wrong_bytecode_rejected','protected_edit_rejected','offline_dependencies_verified','reviewed_build_policy','reviewed_license')):
        return 'PENDING','missing_controls'
    if receipt.get('reviewed_by') in (None,''):
        return 'PENDING','review_required'
    return 'QUALIFIED','reviewed_receipt'


def failure_category(status, reason, trace=None, calls=(), controller_stop=None):
    """Preserve exact reasons separately; no guess from final model prose."""
    trace=trace or {}
    if status=='PASS':return 'none'
    r=str(reason).lower(); stop=str(controller_stop or '').lower()
    if any(x in r for x in ('auth','credential','forbidden','unauthorized')) or any('credential' in str(x).lower() or x.get('http_status') in (401,403) for x in trace.get('diagnostic',[]) if isinstance(x,dict)):
        return 'authentication_or_authorization'
    if 'capability' in r or 'edit_tool' in r:return 'missing_native_capability'
    if 'policy' in r or 'policy' in stop:return 'policy_rejection'
    if 'dependency' in r:return 'dependency_or_infrastructure' if status=='ERROR' else 'dependency_acquisition'
    if 'evidence' in r or 'snapshot' in r or 'verdict_not_bound' in r:return 'evaluation_evidence_failure'
    if 'no_progress' in r or 'no_progress' in stop:return 'no_progress_termination'
    if 'budget' in r or 'budget' in stop:return 'budget_exhaustion'
    if 'bytecode' in r:return 'target_platform_incompatibility'
    if 'identit' in r or 'class_files_missing' in r:return 'behavioral_or_contract_regression'
    if 'tool_invocation' in r:return 'invalid_tool_invocation'
    if 'no_actual_workspace_change' in r:return 'no_implementation'
    if 'maven' in r or 'tests_not_all_passed' in r:return 'functional_build_failure'
    if status=='ERROR':return 'infrastructure_or_runtime_unclassified'
    return 'unclassified_incomplete_or_failed'


def summarize(rows, batch_seconds=None):
    """All attempts included. Unknown cost/time is contagious; no accepted -> undefined."""
    if len({r['attempt_id'] for r in rows})!=len(rows):raise ValueError('Duplicate attempt')
    counts=Counter(r['acceptance'] for r in rows)
    if set(counts)-{'PASS','FAIL','ERROR','INCONCLUSIVE'}:raise ValueError('Unknown status')
    n=len(rows); accepted=counts['PASS']
    def total(k):
        vals=[r.get(k) for r in rows]
        return sum(vals) if vals and all(valid_number(v) for v in vals) else None
    elapsed=total('elapsed_seconds'); cost=total('all_in_cost_usd')
    times=sorted(r['elapsed_seconds'] for r in rows if valid_number(r.get('elapsed_seconds')))
    return dict(attempts=n,accepted=accepted,fail=counts['FAIL'],error=counts['ERROR'],inconclusive=counts['INCONCLUSIVE'],acceptance_rate=accepted/n if n else None,aggregate_attempt_seconds=elapsed,time_per_accepted=elapsed/accepted if accepted and elapsed is not None else None,all_in_cost_usd=cost,cost_per_accepted=cost/accepted if accepted and cost is not None else None,p95_attempt_seconds=times[math.ceil(.95*len(times))-1] if times and len(times)==n else None,batch_seconds=batch_seconds,accepted_per_hour=accepted*3600/batch_seconds if valid_number(batch_seconds) and batch_seconds>0 else None,reported_input_tokens=total('input_tokens'),reported_output_tokens=total('output_tokens'))
