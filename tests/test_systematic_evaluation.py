import io
import zipfile
from types import SimpleNamespace
import pytest
from migration_agent_harness.systematic.core import *
from migration_agent_harness.systematic.history import archive_files, changed_diff, checked_config, normalized
from migration_agent_harness.systematic.foundry import cloud_rows, evaluation_spec, jsonl, submit, retrieve
from migration_agent_harness.systematic.workloads import admission


def row(i,loc,**kw):
    return dict(repo=f'example/repo-{i}',base_commit=f'{i:040x}',num_loc=loc,num_java_files=10,num_pom_xml=1,num_test_cases=10,num_src_test_java_files=3,license='MIT')|kw


def test_stable_stratified_split():
    rows=[row(i,loc) for loc,base in [(1000,0),(3000,10),(10000,20)] for i in range(base+1,base+9)]
    a=nominate(rows);b=nominate(reversed(rows));assert a==b
    assert Counter(x['split'] for x in a)=={'development':6,'frozen':6,'reserve':12}
    assert all(x['qualification']=='PENDING' for x in a)


def test_calibration_excluded_from_holdout():
    x=nominate([row(1,1393,repo='yandex-qatools/uri-differ')])[0]
    assert x['split']=='calibration' and x['task_id']=='mb-java-001'


def test_metadata_exclusions():
    assert nominate([row(1,1000,num_pom_xml=3)])[0]['qualification']=='EXCLUDED'
    assert nominate([row(2,1000,num_test_cases=-1)])[0]['qualification']=='EXCLUDED'


def test_duplicate_repo_rejected():
    with pytest.raises(ValueError):nominate([row(1,1000),row(1,2000)])


def test_projection():
    t=nominate([row(1,1000)])[0]|{'baseline_evidence_sha256':'secret','reference_solution':'secret'}
    assert not {'reference_solution','baseline_evidence_sha256','metadata_tests'}&agent_input(t).keys()


def verdict():
    return {'status':'PASS','reason':'repository_acceptance_pass','exit_code':0,'test_report':{'tests':1,'identities':{'A::x':1},'errors':0,'failures':0,'skipped':0},'class_versions':{'A.class':61}}


@pytest.mark.parametrize('mutation,status',[(lambda x:None,'PASS'),(lambda x:x.update(status='FAIL'),'FAIL'),(lambda x:x.update(status='ERROR'),'ERROR'),(lambda x:x['class_versions'].update({'A.class':52}),'FAIL'),(lambda x:x['class_versions'].clear(),'FAIL'),(lambda x:x['test_report'].update(identities={'B::y':1}),'FAIL'),(lambda x:x['test_report'].update(skipped=1),'FAIL'),(lambda x:x.pop('test_report'),'INCONCLUSIVE'),(lambda x:x.update(reason='unverified'),'INCONCLUSIVE')])
def test_acceptance(mutation,status):
    b=verdict();x=verdict();mutation(x);assert acceptance_from_evidence(x,b)==status


def test_qualification_pending():
    t=nominate([row(1,1000)])[0];assert qualification(t,None)[0]=='PENDING'


def test_qualification_hashes(tmp_path):
    t=nominate([row(1,1000)])[0];folder=tmp_path/t['task_id'];folder.mkdir()
    fields=('source','policy','dependency_catalog','baseline_evidence','negative_control_evidence','target_probe_evidence')
    r={'task_id':t['task_id'],'commit':t['commit'],'image':'acr.test/java@sha256:'+'a'*64,'source_baseline':'PASS','target_probe':'FAIL','target_failure_category':'wrong_bytecode_version','reviewed_by':'reviewer','controls':{k:True for k in ('original_tests_preserved','baseline_identities_captured','required_classes_captured','wrong_bytecode_rejected','protected_edit_rejected','offline_dependencies_verified','reviewed_build_policy','reviewed_license')}}
    for f in fields:
        r[f+'_sha256']=write_once(folder/(f+'.json'),{'example':f})
    write_once(folder/'receipt.json',r)
    assert admission([t],tmp_path)[0]['qualification']=='QUALIFIED'
    (folder/'policy.json').write_text('changed');assert admission([t],tmp_path)[0]['qualification']=='PENDING'


def test_unknown_cost_and_zero_pass():
    rows=[dict(attempt_id='a',acceptance='FAIL',elapsed_seconds=10,all_in_cost_usd=2),dict(attempt_id='b',acceptance='PASS',elapsed_seconds=20,all_in_cost_usd=None)]
    s=summarize(rows);assert s['time_per_accepted']==30 and s['cost_per_accepted'] is None
    assert summarize(rows[:1])['time_per_accepted'] is None


def test_parallel_metrics():
    r=[dict(attempt_id='a',acceptance='PASS',elapsed_seconds=10,all_in_cost_usd=2),dict(attempt_id='b',acceptance='ERROR',elapsed_seconds=12,all_in_cost_usd=3)]
    s=summarize(r,12);assert s['aggregate_attempt_seconds']==22 and s['accepted_per_hour']==300 and s['cost_per_accepted']==5


def test_duplicate_attempt():
    with pytest.raises(ValueError):summarize([{'attempt_id':'x'}]*2)


@pytest.mark.parametrize('name',['../foo','/etc/passwd','foo\\bar','C:/foo','target/a'])
def test_archive_paths(name):
    b=io.BytesIO()
    with zipfile.ZipFile(b,'w') as z:z.writestr(name.replace('\\','/'),b'x')
    raw=b.getvalue()
    if '\\' in name:raw=raw.replace(name.replace('\\','/').encode(),name.encode())
    with pytest.raises(ValueError):archive_files(raw)


def test_diff_preserves_tests():
    b={'pom.xml':b'old','src/test/T.java':b'x'}
    assert changed_diff(b,b|{'pom.xml':b'new'})[0]==['pom.xml']
    with pytest.raises(ValueError):changed_diff(b,b|{'src/test/T.java':b'y'})


def test_immutable(tmp_path):
    p=tmp_path/'a.json';write_once(p,{'a':1});write_once(p,{'a':1})
    with pytest.raises(ValueError):write_once(p,{'a':2})


def test_config_hash(tmp_path):
    write_once(tmp_path/'config.json',{'a':1});write_once(tmp_path/'attempt.json',{'config_hash':'bad'})
    with pytest.raises(ValueError):checked_config(tmp_path)


def test_cloud_mock(tmp_path):
    r=cloud_rows([dict(candidate_id='candidate-x',query='migrate',response='diff',acceptance='PASS',trace_id='private')]);assert 'trace_id' not in r[0]
    path=tmp_path/'review.jsonl';h=jsonl(path,r)
    calls=[]
    def upload(**kw):calls.append(('upload',kw));return SimpleNamespace(id='dataset')
    def evaluator(**kw):calls.append(('evaluator',kw));return SimpleNamespace(name=kw['name'],version='1')
    def create(**kw):calls.append(('create',kw));return SimpleNamespace(id='eval')
    def run(**kw):calls.append(('run',kw));return SimpleNamespace(id='run')
    project=SimpleNamespace(datasets=SimpleNamespace(upload_file=upload),evaluators=SimpleNamespace(create_version=evaluator))
    client=SimpleNamespace(evals=SimpleNamespace(create=create,runs=SimpleNamespace(create=run)))
    with pytest.raises(ValueError):submit(project,client,path,tmp_path/'bad','judge',approved_sha256='bad')
    receipt=submit(project,client,path,tmp_path/'ok','judge',approved_sha256=h,dimensions=('maintainability',))
    assert receipt['run_id']=='run' and [x[0] for x in calls]==['upload','evaluator','evaluator','create','run']
    with pytest.raises(FileExistsError):submit(project,client,path,tmp_path/'ok','judge',approved_sha256=h)


def test_failure_categories():
    assert failure_category('ERROR','CredentialUnavailableError')=='authentication_or_authorization'
    assert failure_category('FAIL','workspace_policy')=='policy_rejection'
    assert failure_category('FAIL','maven_build_or_test_failure')=='functional_build_failure'
    assert failure_category('ERROR','unknown')=='infrastructure_or_runtime_unclassified'


def test_join_and_calibration():
    from migration_agent_harness.systematic.foundry import join_results,calibration_agreement
    lineage={'candidate-x':{'attempt_id':'a','diff_sha256':digest(b'diff')}}
    result={'status':'completed','items':[{'datasource_item':{'candidate_id':'candidate-x','response':'diff'},'status':'fail','results':[{'name':'maintainability','score':2,'reason':'internal API','passed':False}]}]}
    j=join_results(result,lineage);assert j[0]['deterministic_acceptance']=='PASS'
    assert calibration_agreement(j,[])['mean_absolute_error'] is None
    h=[dict(candidate_id='candidate-x',criterion='maintainability',score=3,reason='reviewed',reviewed_by='person')]
    assert calibration_agreement(j,h)['mean_absolute_error']==1
    result['items'][0]['datasource_item']['response']='different'
    with pytest.raises(ValueError):join_results(result,lineage)


@pytest.mark.parametrize('major,status',[(61,'PASS'),(52,'FAIL')])
def test_saved_raw_remote_replay(tmp_path,major,status):
    import base64
    from migration_agent_harness.systematic.history import replay_remote
    xml=b'<testsuite tests="1" failures="0" errors="0" skipped="0"><testcase classname="A" name="x"/></testsuite>'
    fp='a'*64; files={'pom.xml':'b'*64}
    remote={'archive_sha256':fp,'file_hashes':files,'elapsed_seconds':1.0,'remote':{'before':files,'original_files_intact':True,'exit_code':0,'log':'','reports':{'TEST-A.xml':base64.b64encode(xml).decode()},'classes':{'A.class':(bytes.fromhex('cafebabe0000')+major.to_bytes(2,'big')).hex()}}}
    write_once(tmp_path/'remote.json',remote)
    before=(tmp_path/'remote.json').read_bytes()
    assert replay_remote(tmp_path,fp,17,verdict())['status']==status
    assert (tmp_path/'remote.json').read_bytes()==before
    assert len(list(tmp_path.iterdir()))==1
    with pytest.raises(ValueError):replay_remote(tmp_path,'c'*64,17,verdict())
