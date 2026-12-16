"""Model-free contract tests. No Azure, WSL, Docker or upstream clone required."""
from __future__ import annotations

import asyncio
import io
import json
import subprocess
import tarfile
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

import pytest

from sanka_harness.candidate import copy_candidate, load_candidate, package_candidate, tar_candidate
from sanka_harness.contracts import GATES, Pilot, RunPolicy, Task, digest_files, sha, write_once
from sanka_harness.environment import SankaEnvironment
from sanka_harness.evaluator import evaluate_candidate, verdict
from sanka_harness.history import import_legacy_candidate, load_history, read_attempt
from sanka_harness.runner import AdapterOutcome, prepare_run, run_generation
from sanka_harness.telemetry import (PriceCard, UsageObservation, aggregate_usage, cohort_economics,
                                    normalize_for_pricing, price_observations, maf_observation, copilot_observation)
from sanka_harness.workspace import GenerationBudget, RepositoryTools, audit_workspace, create_workspace

SOURCE = {'README.md': b'example fixture\n', 'app/source.py': b'x = 1\n', 'app/tests.py': b'# original tests\n'}
COMMIT = 'a'*40
IDENTITY = {'upstream_commit': COMMIT, 'lock_digest': sha(b'lock'), 'patch_digest': sha(b'patch')}
TASK = Task('drf-fastapi-001', 'development', 'test fixture', sha(b'task'), digest_files(SOURCE))
HOLDOUT = Task('drf-fastapi-002', 'heldout', 'other fixture', sha(b'other task'), sha(b'other source'))
PILOT = Pilot(COMMIT, sha(b'pilot'), (TASK, HOLDOUT))
POLICY = RunPolicy()


def prepare(tmp_path, **kwargs):
    return prepare_run(tmp_path, pilot=PILOT, task=TASK, source=SOURCE, policy=kwargs.pop('policy', POLICY),
                       architecture='mock', revision='b'*40, evaluator_identity=IDENTITY,
                       environment_patch=b'patch', **kwargs)


def make_candidate(tmp_path, overlay=None):
    return package_candidate(tmp_path/'candidate', {'target_app.py': b'app = None\n'} if overlay is None else overlay,
                             'mock-candidate', 'b'*40, 'mock', POLICY)


def report(candidate, failed=None):
    gates = dict.fromkeys(GATES, True)
    if failed: gates[failed] = False
    return {'schema_version': 'sanka-bench/result/v0.2', 'task_id': TASK.task_id,
            'candidate_id': candidate.candidate_id, 'status': 'failed' if failed else 'passed',
            'fully_migrated': not failed, 'hard_gates': gates, 'metrics': {'scenario_count': 1},
            'provenance': {'task_digest': TASK.task_digest, 'source_digest': TASK.source_digest,
                           'candidate_digest': candidate.digest}}


def test_pilot_blocks_heldout_and_loads_manifest(tmp_path):
    p = tmp_path/'pilot.json'
    write_once(p, {'schema_version':'migration-agent-harness/sanka-pilot/v1', 'lane':'drf-fastapi',
                   'upstream_repository':'https://github.com/sankaHQ/bench.git', 'upstream_commit':COMMIT,
                   'tasks':[vars(TASK),vars(HOLDOUT)]})
    pilot = Pilot.load(p)
    assert pilot.task() == TASK
    with pytest.raises(ValueError, match='Held-out'): pilot.task(HOLDOUT.task_id)
    assert pilot.task(HOLDOUT.task_id, allow_heldout=True) == HOLDOUT


def test_source_integrity_and_path_policy(tmp_path):
    root = create_workspace(tmp_path/'ws', SOURCE, TASK.source_digest)
    tools = RepositoryTools(root, SOURCE, POLICY)
    assert tools.call('read','app/source.py') == 'x = 1\n'
    for path in ('../reference.py', '/etc/passwd', 'C:\\secret', 'app/tests.py'):
        assert tools.call('write',path,'x=2').startswith('DENIED')
    assert tools.call('read','../reference.py').startswith('DENIED')
    assert tools.call('write','target_app.py','import rest_framework\n').startswith('Wrote')
    assert 'forbidden serving import' in tools.call('check')
    assert tools.call('write','target_app.py','app = None\n').startswith('Wrote')
    assert tools.call('check').startswith('STATIC CHECKS OK')
    assert tools.freeze() == {'target_app.py': b'app = None\n'}
    assert tools.call('write','target_app.py','x=3').startswith('DENIED')
    assert all('seconds' in row for row in tools.log)


def test_budget_denials_count_and_expiry(tmp_path):
    root = create_workspace(tmp_path/'ws', SOURCE, TASK.source_digest)
    tools = RepositoryTools(root, SOURCE, replace(POLICY,tool_attempts=1))
    assert tools.call('read','../secret').startswith('DENIED')
    assert tools.call('list').startswith('DENIED')
    budget = GenerationBudget(0)
    assert RepositoryTools(root,SOURCE,POLICY,budget=budget).call('list').startswith('DENIED')


def test_audit_rejects_modified_original_and_unexpected_file(tmp_path):
    root = create_workspace(tmp_path/'ws', SOURCE, TASK.source_digest)
    (root/'app/tests.py').write_bytes(b'modified')
    with pytest.raises(ValueError, match='Original source'): audit_workspace(root,SOURCE,POLICY)
    (root/'app/tests.py').write_bytes(SOURCE['app/tests.py'])
    (root/'external.py').write_text('x = 1')
    with pytest.raises(ValueError, match='Unexpected output'): audit_workspace(root,SOURCE,POLICY)


def test_symlink_rejected_where_supported(tmp_path):
    root = create_workspace(tmp_path/'ws', SOURCE, TASK.source_digest)
    outside = tmp_path/'secret'; outside.write_text('secret')
    try: (root/'target_app.py').symlink_to(outside)
    except (OSError, NotImplementedError): pytest.skip('Host does not permit symlinks')
    with pytest.raises(ValueError, match='Unsafe workspace entry'): audit_workspace(root,SOURCE,POLICY)


def test_candidate_digest_transport_and_tamper(tmp_path):
    c = make_candidate(tmp_path)
    assert c.artifact_status == 'PRESENT'
    with tarfile.open(fileobj=io.BytesIO(tar_candidate(c,POLICY))) as t:
        assert set(t.getnames()) == {'overlay','candidate.yaml','overlay/target_app.py'}
        assert t.extractfile('overlay/target_app.py').read() == b'app = None\n'
    assert copy_candidate(c,tmp_path/'copy',POLICY).digest == c.digest
    (c.root/'overlay/target_app.py').write_text('changed')
    with pytest.raises(ValueError, match='digest mismatch'): load_candidate(c.root,POLICY,expected_digest=c.digest)
    with pytest.raises(ValueError, match='changed before transfer'): tar_candidate(c,POLICY)


def test_empty_and_partial_candidates(tmp_path):
    assert make_candidate(tmp_path/'empty',{}).artifact_status == 'EMPTY'
    assert make_candidate(tmp_path/'partial',{'target_settings.py':b'x=1\n'}).artifact_status == 'PARTIAL'


@pytest.mark.parametrize('failed,expected', [(None,'PASS'),('native_target','FAIL'),('source_qualified','ERROR')])
def test_verdict_gate_classification(tmp_path,failed,expected):
    c = make_candidate(tmp_path)
    assert verdict(report(c,failed),0,TASK,c)[0] == expected


def test_verdict_rejects_bad_identity_and_exit(tmp_path):
    c = make_candidate(tmp_path)
    r = report(c)
    assert verdict(r,1,TASK,c)[0] == 'ERROR'
    r['provenance']['candidate_digest'] = 'bad'
    assert verdict(r,0,TASK,c)[0] == 'ERROR'


class FakeEnvironment:
    """Fake only trusted transport/CLI. Exercises real evidence, verdict, and retry code."""
    pilot, policy = PILOT, POLICY
    def __init__(self, candidate, fail=False):
        self.candidate = candidate
        self.fail = fail
        self.reports = {}
        self.commands = []
    def verify(self): return IDENTITY, b'patch'
    def digest(self,path): return TASK.task_digest if path == TASK.path else self.candidate.digest
    def run(self,*args,**kwargs):
        self.commands.append(args)
        if args[0] == 'cat':
            data = self.reports.get(args[1])
            return SimpleNamespace(returncode=0 if data else 1,stdout=json.dumps(data).encode() if data else b'',stderr=b'')
        if args[0] == 'tar':
            assert kwargs['input_bytes'] == tar_candidate(self.candidate,POLICY)
        return SimpleNamespace(returncode=0,stdout=b'',stderr=b'')
    def uv(self,*args,**kwargs):
        assert '--runner' not in args  # upstream default is Docker
        assert kwargs['timeout'] == POLICY.evaluator_seconds
        if self.fail: raise subprocess.TimeoutExpired(args,1,output=b'partial',stderr=b'error')
        self.reports[args[-1]] = report(self.candidate)
        return SimpleNamespace(returncode=0,stdout=b'passed',stderr=b'')
    def image(self): raise AssertionError('Expensive optional image observation should be disabled')


def test_real_runner_freezes_timeout_output_and_records_partial_usage(tmp_path):
    run = prepare(tmp_path)
    async def adapter(ctx):
        ctx.tools.call('write','target_app.py','app = None\n')
        ctx.recorder.usage(UsageObservation('call-1','execute','fake','mock','call',ctx.policy.model,input_tokens=20,output_tokens=5))
        raise TimeoutError()
    out = asyncio.run(run_generation(run,adapter,expected_stages=['execute']))
    assert out.record['execution_status'] == 'TIMEOUT'
    assert out.record['artifact_status'] == 'PRESENT'
    assert out.record['acceptance'] == 'NOT_EVALUATED'
    assert out.record['usage']['reported_totals']['input_tokens'] == 20
    assert not out.record['usage']['coverage_confirmed']
    assert out.candidate
    with pytest.raises(FileExistsError): asyncio.run(run_generation(run,adapter))


def test_runner_separates_limit_reached_and_acceptance(tmp_path):
    run = prepare(tmp_path)
    async def adapter(ctx):
        ctx.tools.call('write','target_app.py','app = None\n')
        return AdapterOutcome('LIMIT_REACHED','mock function limit')
    result = asyncio.run(run_generation(run,adapter))
    assert result.record['execution_status'] == 'LIMIT_REACHED'
    env = FakeEnvironment(result.candidate)
    e = evaluate_candidate(env,TASK,result.candidate,run.root,expected_identity=IDENTITY,generation_id=run.run_id)
    assert e['acceptance'] == 'PASS'  # synthetic report, NOT evidence that app=None is valid
    row = read_attempt(run.root,'v2')
    assert row['execution_status'] == 'LIMIT_REACHED' and row['acceptance'] == 'PASS'


def test_evaluator_retry_preserves_original_failure_and_same_candidate(tmp_path):
    c = make_candidate(tmp_path)
    env = FakeEnvironment(c,fail=True)
    e1 = evaluate_candidate(env,TASK,c,tmp_path,expected_identity=IDENTITY,generation_id='gen-1')
    first = tmp_path/'evaluations'/e1['evaluation_id']
    original = (first/'evaluation.json').read_bytes()
    assert e1['acceptance'] == 'ERROR' and (first/'timeout-stdout.log').read_bytes() == b'partial'
    env.fail = False
    e2 = evaluate_candidate(env,TASK,c,tmp_path,expected_identity=IDENTITY,generation_id='gen-1',retry_of=e1['evaluation_id'])
    assert e2['acceptance'] == 'PASS' and e2['candidate_digest'] == e1['candidate_digest']
    assert e2['evaluation_id'] != e1['evaluation_id'] and e2['remote_attempt'] != e1['remote_attempt']
    assert (first/'evaluation.json').read_bytes() == original
    assert e2['timings']['evaluation_seconds'] >= 0
    with pytest.raises(ValueError, match='Retry must use'): evaluate_candidate(env,TASK,c,tmp_path,expected_identity=IDENTITY,generation_id='other',retry_of=e1['evaluation_id'])


def test_evaluator_identity_drift_fails_before_cli(tmp_path):
    c = make_candidate(tmp_path)
    env = FakeEnvironment(c)
    e = evaluate_candidate(env,TASK,c,tmp_path,expected_identity={**IDENTITY,'patch_digest':'different'},generation_id='gen-1')
    assert e['acceptance'] == 'ERROR' and e['last_phase'] == 'preflight'
    assert not env.commands


def test_usage_unknown_and_no_double_counting():
    r = UsageObservation('1','execute','maf','response','stage','model',input_tokens=100,output_tokens=20)
    audit = aggregate_usage([r],expected_stages=['execute','review'])
    assert audit['reported_totals']['input_tokens'] is None and audit['known_subtotals']['input_tokens'] == 100
    assert audit['missing_stages'] == ['review']
    with pytest.raises(ValueError, match='Duplicate'): aggregate_usage([r,r])
    with pytest.raises(ValueError, match='overlaps'): aggregate_usage([r,replace(r,observation_id='2',scope='call')])
    assert normalize_for_pricing(r) is None


def test_cache_pricing_requires_explicit_semantics_and_coverage():
    r = UsageObservation('1','execute','fake','provider','stage','test',model_reported='test',
        input_tokens=100_000,output_tokens=20_000,cache_read_tokens=70_000,cache_write_tokens=5_000,
        reasoning_tokens=5_000,input_semantics='inclusive',output_billable_confirmed=True,complete=True)
    card = PriceCard('test',2,.2,2.5,10,'synthetic rates')
    assert normalize_for_pricing(r)['uncached_input_tokens'] == 25_000
    assert price_observations([r],card)['estimated_model_usd'] == pytest.approx(.2765)
    assert price_observations([replace(r,input_semantics='unknown')],card)['estimated_model_usd'] is None
    assert price_observations([replace(r,cache_write_tokens=None)],card)['estimated_model_usd'] is None
    assert price_observations([replace(r,complete=False)],card)['estimated_model_usd'] is None
    assert price_observations([r],card,expected_stages=['execute','review'])['estimated_model_usd'] is None
    assert normalize_for_pricing(replace(r,input_tokens=1)) is None
    assert normalize_for_pricing(replace(r,input_semantics='exclusive'))['uncached_input_tokens'] == 100_000


def test_sdk_adapters_preserve_unknowns():
    m = maf_observation(SimpleNamespace(usage_details={'input_token_count':10,'output_token_count':2}),observation_id='m',stage='execute',requested_model='model')
    c = copilot_observation(SimpleNamespace(type='assistant.usage',data=SimpleNamespace(input_tokens=20,output_tokens=3,model='model',cache_read_tokens=10)),observation_id='c',stage='execute',requested_model='model')
    assert m.input_tokens == 10 and m.cache_read_tokens is None and m.cache_write_tokens is None
    assert c.cache_read_tokens == 10 and c.input_semantics == 'unknown' and not c.complete


def test_cohort_includes_failed_cost_and_unknowns():
    rows = [{'run_id':'1','acceptance':'PASS','estimated_model_usd':1.0}, {'run_id':'2','acceptance':'FAIL','estimated_model_usd':.5}]
    assert cohort_economics(rows)['cost_per_observed_accepted_usd'] == 1.5
    rows.append({'run_id':'3','acceptance':'NOT_EVALUATED','estimated_model_usd':None})
    totals = cohort_economics(rows)
    assert totals['estimated_model_total_usd'] is None and totals['known_model_subtotal_usd'] == 1.5
    assert totals['unresolved_acceptance'] == 1
    with pytest.raises(ValueError,match='Duplicate'): cohort_economics(rows+rows[:1])


def test_history_retains_failed_attempt_partial_usage_and_limit(tmp_path):
    failed = tmp_path/'copilot'/'failed'; failed.mkdir(parents=True)
    write_once(failed/'generation.json',{'agent_error':'TimeoutError','agent_seconds':422,'target_files':['target_settings.py']})
    write_once(failed/'usage-events.json',[{'input_tokens':100,'output_tokens':20,'cache_read_tokens':80}])
    maf = tmp_path/'maf'/'passed'; maf.mkdir(parents=True)
    write_once(maf/'generation.json',{'agent_error':None,'usage':{'input_tokens':62,'output_tokens':34}})
    write_once(maf/'evaluation.json',{'acceptance':'PASS','evaluation_seconds':395})
    (maf/'agent-final.txt').write_text('Function invocation limit reached before a final answer could be produced.')
    rows = load_history(tmp_path)
    by_lane = {r['architecture']:r for r in rows}
    assert by_lane['copilot']['execution_status'] == 'TIMEOUT' and by_lane['copilot']['input_tokens'] == 100
    assert by_lane['maf']['execution_status'] == 'LIMIT_REACHED' and by_lane['maf']['acceptance'] == 'PASS'


def test_import_legacy_candidate_does_not_modify_origin(tmp_path):
    origin = tmp_path/'maf'/'historic'; origin.mkdir(parents=True)
    c = make_candidate(origin)
    write_once(origin/'provenance.json',{**IDENTITY,'task':vars(TASK)})
    record = {'run_dir':str(origin),'run_id':'historic','task_id':TASK.task_id,'candidate_digest':c.digest,'candidate_id':c.candidate_id}
    root,copy,identity = import_legacy_candidate(record,tmp_path/'regrades',POLICY,TASK)
    assert copy.digest == c.digest and identity == IDENTITY
    assert json.loads((root/'import.json').read_text())['is_new_generation'] is False
    assert load_candidate(c.root,POLICY).digest == c.digest


def test_native_export_handoff_does_not_use_fake_tool_counts(tmp_path):
    run = prepare(tmp_path)
    exported = create_workspace(tmp_path/'native-export', SOURCE, TASK.source_digest)
    (exported/'target_app.py').write_text('app = None\n')
    async def adapter(ctx):
        with ctx.recorder.stage('native-execute','mock'):
            # Represents a trusted stopped sandbox export; not a real sandbox.
            ctx.admit_native_workspace(exported)
        raise TimeoutError()
    result = asyncio.run(run_generation(run,adapter))
    assert result.record['execution_status'] == 'TIMEOUT'
    assert result.record['artifact_origin'] == 'audited_native_workspace_export'
    assert result.record['tool_attempts'] == 0 and result.candidate.target_files == ('target_app.py',)
    assert result.record['tool_count_scope'] == 'controlled repository tool attempts only'
    events = [json.loads(line) for line in (run.root/'events.jsonl').read_text().splitlines()]
    assert any(e['event'] == 'stage.finished' for e in events)


def test_native_export_rejects_test_tampering(tmp_path):
    run = prepare(tmp_path)
    exported = create_workspace(tmp_path/'native-export', SOURCE, TASK.source_digest)
    (exported/'app/tests.py').write_text('weakened tests')
    async def adapter(ctx):
        ctx.admit_native_workspace(exported)
        return AdapterOutcome()
    result = asyncio.run(run_generation(run,adapter))
    assert result.record['execution_status'] == 'ERROR'
    assert result.record['artifact_status'] == 'INTEGRITY_ERROR'
    assert result.candidate is None


def test_local_git_environment_and_exact_source_bytes(tmp_path):
    import shutil
    if not shutil.which('git'): pytest.skip('Git unavailable')
    root = tmp_path/'upstream'; root.mkdir()
    def git(*args): return subprocess.run(['git',*args],cwd=root,check=True,capture_output=True).stdout
    git('init','-q'); git('config','user.name','Offline Test'); git('config','user.email','offline@example.invalid')
    git('config','core.autocrlf','false'); git('config','commit.gpgsign','false')
    hooks = root/'.git'/'offline-hooks'; hooks.mkdir(); git('config','core.hooksPath',str(hooks))
    git('remote','add','origin','https://github.com/sankaHQ/bench.git')
    (root/'pyproject.toml').write_text('[project]\nname="fixture"\nversion="0.0.1"\n')
    (root/'uv.lock').write_text('[[package]]\nname="fixture"\nversion="0.0.1"\n')
    for name,data in SOURCE.items():
        p = root/TASK.path/'source'/name; p.parent.mkdir(parents=True,exist_ok=True); p.write_bytes(data)
    git('add','.'); git('commit','-qm','fixture')
    revision = git('rev-parse','HEAD').decode().strip()
    pilot = replace(PILOT,upstream_commit=revision)
    env = SankaEnvironment(root,pilot,POLICY,windows=False)
    identity,patch = env.verify()
    assert identity['upstream_commit'] == revision and patch == b''
    assert env.source(TASK) == SOURCE
    with pytest.raises(ValueError,match='Held-out'): env.source(HOLDOUT)
    (root/'uv.lock').write_text('[[package]]\nname="fixture"\nversion="0.0.2"\n')
    with pytest.raises(ValueError,match='Locked package versions'): env.verify()
    (root/'uv.lock').write_text('[[package]]\nname="fixture"\nversion="0.0.1"\n')
    (root/TASK.path/'source/app/tests.py').write_text('changed')
    with pytest.raises(ValueError,match='Unexpected tracked'): env.verify()


def test_optional_image_observer_timeout_does_not_invalidate_valid_grade(tmp_path):
    candidate = make_candidate(tmp_path)
    env = FakeEnvironment(candidate)
    env.policy = replace(POLICY,observe_evaluator_image=True)
    def slow_image(): raise subprocess.TimeoutExpired(['hash'],1)
    env.image = slow_image
    e = evaluate_candidate(env,TASK,candidate,tmp_path,expected_identity=IDENTITY,generation_id='gen-1')
    assert e['acceptance'] == 'PASS'
    assert len(e['image_observation_errors']) == 2
    assert e['image_before'] is None and e['image_after'] is None
