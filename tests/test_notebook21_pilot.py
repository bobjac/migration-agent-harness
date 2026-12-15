"""Focused offline regression tests. Fake build transport is not a Java build."""
from copy import deepcopy
from pathlib import Path
import json
import shutil
from types import SimpleNamespace
import pytest

from migration_agent_harness.systematic import pilot, pilot_contract as pc

MAIN='src/main/java/example/Service.java'
TEST='src/test/java/example/ServiceTest.java'
FIXTURE='src/test/java/example/Fixture.java'
BASE='trusted.azurecr.io/java-executor@sha256:'+'a'*64
IMAGE='sha256:'+'b'*64


def trace_and_case(fixture=False):
    case={'task_id':'nb21-fake-b' if fixture else 'nb21-fake-a',
          'repo':'example/repository-b' if fixture else 'example/repository-a',
          'commit':'a'*40,'license_file':'LICENSE','role':'exploratory_comparison',
          'source_java':8,'target_java':17,'metadata_tests':1,'objective':'Port to Java 17',
          'trace_file':'fake.json','fixture_path':FIXTURE if fixture else None,
          'reference_production_files':1,'trace_edits':3 if fixture else 2}
    prefix='/tmp/workdir/baseline_strands_min_20260129/'+case['repo'].split('/')[-1]+'/'
    def replacement(path,old,new):
        return {'toolUse':{'name':'editor','input':{'command':'str_replace','path':prefix+path,'old_str':old,'new_str':new}}}
    items=[replacement('pom.xml','java8','java17'),replacement(MAIN,'old','new')]
    if fixture: items.append(replacement(FIXTURE,'legacy','compatible'))
    items.append({'toolUse':{'name':'restricted_shell','input':{'command':'DO NOT EXECUTE THIS'}}})
    trace={'min_migration_success':True,'max_migration_success':True,'trajectory':[{'role':'assistant','content':items}]}
    raw=json.dumps(trace).encode(); case['trace_blob']=pc.git_blob_sha(raw)
    return case,raw


def populate_source(path,fixture=False):
    files={'pom.xml':'java8','LICENSE':'Apache License\nVersion 2.0',MAIN:'old',TEST:'unchanged'}
    if fixture:files[FIXTURE]='legacy'
    for k,v in files.items():
        f=path/k; f.parent.mkdir(parents=True,exist_ok=True); f.write_text(v,encoding='utf-8')
    return path


def verdict(java):
    return {'status':'PASS','reason':'build_tests_bytecode_pass','exit_code':0,
            'test_report':{'tests':1,'identities':{'example.ServiceTest::test':1},'failures':0,'errors':0,'skipped':0},
            'class_versions':{'example/Service.class':52 if java==8 else 61}}


def test_pinned_trace_replay_is_literal_and_scoped(tmp_path):
    case,raw=trace_and_case(); root=populate_source(tmp_path/'source')
    edits=pc.parse_reference_edits(raw,case)
    assert len(edits)==2
    pc.apply_edits(root,edits)
    assert (root/MAIN).read_text()=='new'
    assert (root/TEST).read_text()=='unchanged'
    with pytest.raises(ValueError,match='not unique'):
        pc.apply_edits(root,edits)


def test_trace_blob_tamper_rejected():
    case,raw=trace_and_case()
    with pytest.raises(ValueError,match='blob'):
        pc.parse_reference_edits(raw+b' ',case)


@pytest.mark.parametrize('kind', ['test_edit','new_file','delete_file','unsupported_op','false_success'])
def test_trace_rejects_unexpected_operations(kind):
    case,raw=trace_and_case(); tr=json.loads(raw)
    first=tr['trajectory'][0]['content'][0]['toolUse']['input']
    if kind=='test_edit': first['path']=first['path'].replace('pom.xml',TEST)
    elif kind in ('new_file','delete_file','unsupported_op'): first['command']={'new_file':'create','delete_file':'delete','unsupported_op':'insert'}[kind]
    else: tr['max_migration_success']=False
    raw=json.dumps(tr).encode(); case['trace_blob']=pc.git_blob_sha(raw)
    with pytest.raises(ValueError):pc.parse_reference_edits(raw,case)


@pytest.mark.parametrize('name',['../bad','/bad','a\\b','a/target/x','a/CON','a//b','a:foo','a/.git/x','a/foo.'])
def test_unsafe_paths(name):
    with pytest.raises(ValueError):pc.safe_relative(name)


def test_protected_files_and_new_files_rejected(tmp_path):
    w=populate_source(tmp_path/'start'); policy=pc.make_policy(w)
    (w/MAIN).write_text('new'); assert pc.workspace_policy(w,policy)[0]
    (w/'pom.xml').write_text('different'); assert not pc.workspace_policy(w,policy)[0]
    (w/'pom.xml').write_text('java8'); (w/TEST).write_text('changed'); assert not pc.workspace_policy(w,policy)[0]
    (w/TEST).write_text('unchanged'); (w/'extra.java').write_text('new'); assert not pc.workspace_policy(w,policy)[0]


@pytest.mark.parametrize('field,value,reason',[
    ('class_versions',{'example/Service.class':52},'wrong_bytecode_version'),
    ('class_versions',{},'original_class_files_missing'),
    ('test_report',{'tests':1,'identities':{'different::test':1},'errors':0,'failures':0,'skipped':0},'original_test_identities_changed'),
    ('test_report',{'tests':0,'identities':{},'errors':0,'failures':0,'skipped':0},'missing_classes_or_tests_not_all_passed'),
    ('exit_code',1,'missing_classes_or_tests_not_all_passed'),
])
def test_acceptance_negative_controls(field,value,reason):
    b=verdict(8); r=verdict(17); r[field]=value
    got=pc.acceptance_gate(r,b)
    assert got['status']=='FAIL' and got['reason']==reason


def test_positive_and_fixture_baseline():
    assert pc.acceptance_gate(verdict(17),verdict(8))['reason']=='repository_acceptance_pass'
    assert pc.same_baseline(verdict(8),verdict(8))
    assert not pc.same_baseline(verdict(8),verdict(17))
    assert not pc.source_challenge({'status':'ERROR','reason':'offline_dependency_unavailable'})
    assert not pc.source_challenge({'status':'FAIL','reason':'wrong_bytecode_version'})


class FakeQ:
    """Mock existing V2 functions for orchestration tests, never real execution."""
    def __init__(self): self.builds=[]; self.fail_case=None
    def snapshot(self, directory):
        files=pc.tree_hashes(directory); return json.dumps(files,sort_keys=True).encode(),files
    def export_source(self,case,cache,source,allow_fetch):
        populate_source(source,fixture=bool(case.get('fixture_path')))
        raw,files=self.snapshot(source)
        return {'file_hashes':files,'archive_sha256':pc.sha256(raw),'commit':case['commit']}
    def offline_build(self,source,image,java,folder):
        folder=Path(folder); folder.mkdir(parents=True,exist_ok=False)
        raw,files=self.snapshot(source)
        (folder/'candidate.zip').write_bytes(raw)
        record={'archive_sha256':pc.sha256(raw),'file_hashes':files,'image_id':image,'java':java}
        pilot._write(folder/'snapshot.json',{'archive_sha256':pc.sha256(raw),'file_hashes':files})
        observed=verdict(java)
        if folder.name=='start-java17': observed={'status':'FAIL','reason':'maven_build_or_test_failure'}
        if self.fail_case and self.fail_case in str(folder) and folder.name=='original-java8':
            observed={'status':'ERROR','reason':'offline_dependency_unavailable'}
        record['observed']=observed
        pilot._write(folder/'remote.json',record); pilot._write(folder/'verdict.json',observed)
        self.builds.append(folder.name)
        return observed
    def replay(self,folder,java):
        raw=(folder/'candidate.zip').read_bytes(); row=pilot._read(folder/'remote.json')
        assert pc.sha256(raw)==row['archive_sha256']
        if row['java']!=java:return {'status':'FAIL','reason':'wrong_bytecode_version'}
        return row['observed']
    def image_info(self,image):return {'Id':image}


@pytest.fixture
def fake_run(tmp_path,monkeypatch):
    root=tmp_path/'repo'; root.mkdir()
    a,araw=trace_and_case(); b,braw=trace_and_case(True)
    spec={'cases':[a,b],'calibration':{'manifest':'benchmarks/smoke/mb-java-001.json','deployment_receipt':'artifacts/azure-remote/mb-java-001/deployment.json','task_id':'mb-java-001'}}
    pilot._write(root/'benchmarks/pilots/nb21-cases.json',spec)
    q=FakeQ()
    monkeypatch.setattr(pilot,'_q',lambda:q)
    monkeypatch.setattr(pilot,'_ensure_base',lambda config,discovery:BASE)
    monkeypatch.setattr(pilot,'_download_trace',lambda spec,case,path:{a['task_id']:araw,b['task_id']:braw}[case['task_id']])
    def seed(config,work,run,base):
        catalog={'org/example/dep/1/dep-1.jar':'a'*64}
        h=pc.fingerprint(catalog)
        pilot._write(run/'acquisition.json',{'mode':'mocked','status':'PASS'})
        pilot._write(run/'dependency-catalog.json',{'files':catalog,'catalog_sha256':h})
        row={'base_image':base,'image_id':IMAGE,'catalog_sha256':h,'cache_verified':True}
        pilot._write(run/'image.json',row)
        return row
    monkeypatch.setattr(pilot,'_seed',seed)
    return root,q,a,b


def approved(root,mode='offline',attempt='r1'):
    return pilot.Config(root,mode=mode,approved_isolated_host=True,approval_note='TEST MOCK ONLY',
                       base_image=BASE,approved_restricted_egress=(mode=='acquire'),
                       acquisition_network='mock-net' if mode=='acquire' else '',attempt=attempt)


def test_inspect_does_not_create_state(fake_run):
    root,q,*_=fake_run
    assert pilot.run(pilot.Config(root))['status']=='INSPECTED'
    assert not (root/'artifacts').exists()
    assert q.builds==[]


def test_approval_blocks_before_build(fake_run):
    root,q,*_=fake_run
    with pytest.raises(ValueError,match='isolated'):
        pilot.run(pilot.Config(root,mode='offline'))
    with pytest.raises(ValueError,match='externally enforced'):
        pilot.run(pilot.Config(root,mode='acquire',approved_isolated_host=True,approval_note='mock',approved_restricted_egress=True,acquisition_network='bridge'))
    assert q.builds==[]


def test_prepare_then_two_case_run_and_resume(fake_run,tmp_path):
    root,q,a,b=fake_run
    prepared=pilot.run(pilot.Config(root,mode='prepare'))
    assert prepared['status']=='PREPARED' and q.builds==[]
    out=pilot.run(approved(root))
    assert out['status']=='READY' and out['ready_comparison_cases']==2
    assert len(q.builds)==7 # 3 builds plus 4 for the adapted fixture
    path=root/out['manifest']; assert path.exists()
    projection=(root/out['agent_inputs']).read_text()
    assert 'reference' not in projection and 'evidence' not in projection and 'policy_path' not in projection
    out2=pilot.run(approved(root))
    assert out2['manifest']==out['manifest'] and len(q.builds)==7
    assert all(c['reason']=='reused_verified_attempt' for c in out2['cases'])
    loaded=pilot.load_case(root,path,a['task_id'])
    assert loaded['writable']=={MAIN}
    with pytest.raises(ValueError,match='outside'):
        pilot.fresh_workspace(loaded,root/'agent')
    ws=pilot.fresh_workspace(loaded,tmp_path/'isolated-agent')
    assert (ws/MAIN).read_text()=='old'
    assert (ws/'pom.xml').read_text()=='java17'
    (ws/TEST).write_text('tampered')
    assert pilot.evaluate_candidate(loaded,ws,tmp_path/'candidate-evidence')['status']=='FAIL'
    assert len(q.builds)==7


def test_partial_and_mode_switch_retry_only_failed_case(fake_run):
    root,q,a,b=fake_run
    q.fail_case=b['task_id']
    first=pilot.run(approved(root))
    assert first['status']=='PARTIAL' and first['ready_comparison_cases']==1
    calls=len(q.builds)
    second=pilot.run(approved(root))
    assert second['manifest']==first['manifest'] and len(q.builds)==calls
    q.fail_case=None
    final=pilot.run(approved(root,mode='acquire'))
    assert final['status']=='READY' and len(q.builds)==calls+4
    assert (root/'artifacts/q21'/b['task_id']/'r1-offline/summary.json').exists()


def test_damaged_evidence_fails_replay(fake_run):
    root,q,a,b=fake_run
    result=pilot.run(approved(root)); manifest=root/result['manifest']
    row=pilot._read(manifest)['cases'][0]
    key=next(k for k in row['evidence'] if k.endswith('candidate.zip'))
    p=root/key; p.write_bytes(p.read_bytes()+b'tampered')
    with pytest.raises(ValueError,match='Evidence changed'):
        pilot.load_case(root,manifest,row['task_id'])


def test_changed_prepared_source_rejected(fake_run):
    root,q,a,b=fake_run
    pilot.run(pilot.Config(root,mode='prepare'))
    (root/'artifacts/q21'/a['task_id']/'p1/start'/MAIN).write_text('changed')
    result=pilot.run(approved(root))
    assert result['status']=='PARTIAL'
    assert 'snapshot changed' in result['cases'][0]['reason']
