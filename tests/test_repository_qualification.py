import base64
import io
import json
import shutil
import tarfile
from pathlib import Path
from types import SimpleNamespace

import pytest

from migration_agent_harness.evaluation.azure_sessions import snapshot
from migration_agent_harness.systematic import qualification as q
from migration_agent_harness.systematic.core import (
    DATASET,
    REVISION,
    digest,
    fingerprint,
    read,
    write_once,
)

POM='''<project xmlns="http://maven.apache.org/POM/4.0.0"><modelVersion>4.0.0</modelVersion><groupId>example</groupId><artifactId>migration</artifactId><version>1.0</version><dependencies><dependency><groupId>example</groupId><artifactId>lib</artifactId><version>1.0</version><exclusions><exclusion><groupId>x</groupId><artifactId>y</artifactId></exclusion></exclusions></dependency></dependencies><build><plugins><plugin><artifactId>maven-compiler-plugin</artifactId><version>3.3</version><configuration><source>1.8</source><target>1.8</target><encoding>UTF-8</encoding></configuration></plugin></plugins></build></project>'''
IMAGE='example.azurecr.io/migration-qualification/test@sha256:'+'a'*64
BASE='example.azurecr.io/base@sha256:'+'b'*64
IID='sha256:'+'c'*64

@pytest.fixture
def source(tmp_path):
    w=tmp_path/'source';w.mkdir()
    for name,text in {'pom.xml':POM,'src/main/java/A.java':'class A {}','src/test/java/ATest.java':'class ATest {}','README.md':'example'}.items():
        p=w/name;p.parent.mkdir(parents=True,exist_ok=True);p.write_text(text,encoding='utf-8')
    raw,files=snapshot(w)
    policy=q.make_policy(w,{'archive_sha256':digest(raw),'file_hashes':files,'production_java':['src/main/java/A.java']})
    return w,policy

@pytest.mark.parametrize('name',['../foo','a/../b','a\\b','C:/foo','/foo','a//b','CON.txt','a/NUL','a/target/x','a/.git/x','a.','a\x00b'])
def test_path_rejected(name):
    with pytest.raises(ValueError):q.safe_path(name)

def test_narrow_pom(source):
    w,p=source
    assert q.workspace_policy(w,p)[0]
    target=p['variants'][1];assert '<release>17</release>' in target and '<encoding>UTF-8</encoding>' in target and '<exclusions>' in target
    (w/'pom.xml').write_text(target);assert q.workspace_policy(w,p)[0]
    (w/'pom.xml').write_text(target.replace('<version>1.0</version>','<version>2.0</version>',1));assert not q.workspace_policy(w,p)[0]
    (w/'pom.xml').write_text(target);(w/'src/test/java/ATest.java').write_text('changed');assert not q.workspace_policy(w,p)[0]


def test_static_preparation_review_is_advisory_and_read_only(source,tmp_path):
    w,policy=source
    folder=tmp_path/'prepared';folder.mkdir()
    shutil.copytree(w,folder/'source')
    raw,files=snapshot(folder/'source')
    receipt={'archive_sha256':digest(raw),'file_hashes':files,'production_java':['src/main/java/A.java']}
    source_hash=write_once(folder/'source.json',receipt)
    policy_hash=write_once(folder/'policy.json',policy)
    write_once(folder/'preparation.json',{'status':'READY_FOR_REVIEW','task_id':'mb20-test','commit':'a'*40,
        'source_sha256':source_hash,'policy_sha256':policy_hash})
    for index,pom in enumerate(policy['variants']):
        (folder/f'pom-variant-{index}.xml').write_text(pom,encoding='utf-8')
    before={p.relative_to(folder).as_posix():digest(p.read_bytes()) for p in folder.rglob('*') if p.is_file()}

    review=q.static_preparation_review(folder)

    after={p.relative_to(folder).as_posix():digest(p.read_bytes()) for p in folder.rglob('*') if p.is_file()}
    assert review['recommendation']=='FURTHER_INVESTIGATION'
    assert review['reviewed_by']=='' and review['notes']
    assert review['license_reviewed'] is False
    assert review['build_plugins_and_parents_reviewed'] is False
    assert review['policy_and_dependencies_reviewed'] is False
    assert any('transitive dependencies' in item for item in review['cannot_verify'])
    assert before==after and not (folder/'review.json').exists()


def test_static_approval_recommendation_does_not_attest_review(source,tmp_path):
    w,_=source
    pom=w/'pom.xml'
    pom.write_text(POM.replace('<dependencies>','<licenses><license><name>MIT</name></license></licenses><dependencies>',1),encoding='utf-8')
    (w/'LICENSE').write_text('MIT License\nPermission is hereby granted, free of charge, to any person obtaining a copy.\n',encoding='utf-8')
    raw,files=snapshot(w)
    receipt={'archive_sha256':digest(raw),'file_hashes':files,'production_java':['src/main/java/A.java']}
    policy=q.make_policy(w,receipt)
    folder=tmp_path/'prepared';folder.mkdir()
    shutil.copytree(w,folder/'source')
    source_hash=write_once(folder/'source.json',receipt)
    policy_hash=write_once(folder/'policy.json',policy)
    write_once(folder/'preparation.json',{'status':'READY_FOR_REVIEW','task_id':'mb20-test','commit':'a'*40,
        'source_sha256':source_hash,'policy_sha256':policy_hash})
    for index,variant in enumerate(policy['variants']):
        (folder/f'pom-variant-{index}.xml').write_text(variant,encoding='utf-8')

    review=q.static_preparation_review(folder)

    assert review['recommendation']=='APPROVAL_RECOMMENDED'
    assert review['cannot_verify']
    assert review['license_reviewed'] is False
    assert review['build_plugins_and_parents_reviewed'] is False
    assert review['policy_and_dependencies_reviewed'] is False


def test_static_preparation_review_requires_ready_status(tmp_path):
    folder=tmp_path/'prepared';folder.mkdir()
    write_once(folder/'preparation.json',{'status':'PENDING'})
    with pytest.raises(ValueError,match='READY_FOR_REVIEW'):
        q.static_preparation_review(folder)


def test_dependency_alternative(source):
    w,p=source;changes=[{'groupId':'example','artifactId':'lib','from':'1.0','to':'2.0'}]
    p=q.make_policy(w,{'archive_sha256':p['source_sha256'],'file_hashes':p['original_files'],'production_java':['src/main/java/A.java']},[changes])
    (w/'pom.xml').write_text(p['variants'][2]);assert q.workspace_policy(w,p)[0]
    assert '<exclusions>' in p['variants'][2]
    (w/'pom.xml').write_text(p['variants'][2].replace('<version>2.0</version>','<version>3.0</version>'));assert not q.workspace_policy(w,p)[0]


def test_pom_dtd():
    with pytest.raises(ValueError):q.target_pom('<!DOCTYPE project>'+POM)


def test_compiler_override_requires_review():
    with pytest.raises(ValueError):q.target_pom(POM.replace('<configuration>','<executions/><configuration>'))


def tar_bytes(entries):
    b=io.BytesIO()
    with tarfile.open(fileobj=b,mode='w') as t:
        for name,content,kind in entries:
            i=tarfile.TarInfo(name);i.type=kind;i.size=len(content) if kind==tarfile.REGTYPE else 0
            if kind==tarfile.SYMTYPE:i.linkname='../outside'
            t.addfile(i,io.BytesIO(content) if kind==tarfile.REGTYPE else None)
    return b.getvalue()


def test_cache_archive(tmp_path):
    raw=tar_bytes([('m2',b'',tarfile.DIRTYPE),('m2/a/b.jar',b'jar',tarfile.REGTYPE),('m2/a/b.lastUpdated',b'x',tarfile.REGTYPE)])
    assert q.extract_cache_tar(raw,tmp_path/'m2')=={'a/b.jar':digest(b'jar')}
    assert not (tmp_path/'m2/a/b.lastUpdated').exists()

@pytest.mark.parametrize('name,kind',[('m2/../outside.jar',tarfile.REGTYPE),('m2/a\\b.jar',tarfile.REGTYPE),('m2/a.jar',tarfile.SYMTYPE),('m2/a.jar',tarfile.LNKTYPE),('other/a.jar',tarfile.REGTYPE)])
def test_cache_unsafe(tmp_path,name,kind):
    with pytest.raises(ValueError):q.extract_cache_tar(tar_bytes([(name,b'x',kind)]),tmp_path/'m2')


def make_out(source,java,major=52,exit_code=0,log='',image=IID):
    raw,files=snapshot(source);h=digest(raw)
    xml=b'<testsuite tests="1" failures="0" errors="0" skipped="0"><testcase classname="ATest" name="testA"/></testsuite>'
    r={'protocol':'mb18-v1','archive_sha256':h,'java':java,'before':files,'original_files_intact':True,'exit_code':exit_code,'timed_out':False,'log':log,'reports':{'TEST-ATest.xml':base64.b64encode(xml).decode()},'classes':{'A.class':'cafebabe0000'+f'{major:04x}'}}
    return raw,{'archive_sha256':h,'file_hashes':files,'remote':r,'java':java,'elapsed_seconds':1.0,'image_id':image}


def fake_build(source,image,java,folder):
    p=Path(source)/'pom.xml';major=61 if '<release>17</release>' in p.read_text() else 52
    raw,out=make_out(source,java,major,image=image);folder=Path(folder);folder.mkdir(parents=True)
    (folder/'candidate.zip').write_bytes(raw);write_once(folder/'snapshot.json',{'archive_sha256':out['archive_sha256'],'file_hashes':out['file_hashes']});write_once(folder/'remote.json',out)
    v=q.interpret(out,java,folder,[]);v['archive_sha256']=out['archive_sha256'];write_once(folder/'verdict.json',v);return v


def test_replay_and_controls(source,tmp_path,monkeypatch):
    w,p=source;monkeypatch.setattr(q,'offline_build',fake_build)
    result=q.qualification_runs(w,p,IID,tmp_path/'run')
    assert result['status']=='READY_FOR_QUALIFICATION_REVIEW' and result['positive_java17_control'] and all(result['controls'].values())
    assert result['original_target']['reason']=='wrong_bytecode_version'
    (tmp_path/'run/baseline-java8/candidate.zip').write_bytes(b'changed')
    with pytest.raises(ValueError):q.replay(tmp_path/'run/baseline-java8',8)


def test_target_dependency_error_not_admitted(source,tmp_path,monkeypatch):
    w,p=source
    def build(src,image,java,folder):
        if java==17:return {'status':'ERROR','reason':'offline_dependency_unavailable'}
        return fake_build(src,image,java,folder)
    monkeypatch.setattr(q,'offline_build',build)
    assert q.qualification_runs(w,p,IID,tmp_path/'run')['status']=='PENDING'


def test_already_target_compatible_excluded(source,tmp_path,monkeypatch):
    w,p=source
    def build(src,image,java,folder):
        v=fake_build(src,image,java,folder)
        if java==17:v.update(status='PASS',reason='build_tests_bytecode_pass',class_versions={'A.class':61})
        return v
    monkeypatch.setattr(q,'offline_build',build)
    assert q.qualification_runs(w,p,IID,tmp_path/'run')['reason']=='already_java17_compatible'


def prepare_fixture(root,task,monkeypatch,*,registry=True):
    prepared=root/'prepared'/task['task_id'];prepared.mkdir(parents=True);w=prepared/'source';w.mkdir()
    for name,text in {'pom.xml':POM,'src/main/java/A.java':'class A {}','src/test/java/ATest.java':'class ATest {}'}.items():
        p=w/name;p.parent.mkdir(parents=True,exist_ok=True);p.write_text(text,encoding='utf-8')
    raw,files=snapshot(w);src={'archive_sha256':digest(raw),'file_hashes':files,'production_java':['src/main/java/A.java']};policy=q.make_policy(w,src)
    h1=write_once(prepared/'source.json',src);h2=write_once(prepared/'policy.json',policy)
    prep={'status':'READY_FOR_REVIEW','task_id':task['task_id'],'commit':task['commit'],'source_sha256':h1,'policy_sha256':h2}
    write_once(prepared/'preparation.json',prep)
    rev=write_once(prepared/'review.json',{**prep,'license_reviewed':True,'build_plugins_and_parents_reviewed':True,'policy_and_dependencies_reviewed':True,'reviewed_by':'test fixture','notes':'Synthetic evidence, not actual qualification'})
    run=root/'runs'/task['task_id'];run.mkdir(parents=True)
    write_once(run/'intent.json',{'task_id':task['task_id'],'commit':task['commit'],'prepared_source_sha256':h1,'prepared_policy_sha256':h2,'review_sha256':rev,'base_image':BASE})
    catalog={'a.jar':digest(b'jar')};write_once(run/'dependency_catalog.json',{'files':catalog,'catalog_sha256':fingerprint(catalog)})
    write_once(run/'local-image.json',{'image_id':IID,'catalog_sha256':fingerprint(catalog),'base_image':BASE,'cache_verified':True});write_once(run/'acquisition.json',{'status':'PASS'})
    monkeypatch.setattr(q,'offline_build',fake_build)
    result=q.qualification_runs(w,policy,IID,run)
    h=write_once(run/'execution-summary.json',result)
    write_once(run/'qualification-review.json',{'task_id':task['task_id'],'execution_summary_sha256':h,'reviewed_by':'test','target_requirement_confirmed':True,'offline_probes_reviewed':True,'migration_feasible_under_policy':True,'evidence_notes':'Synthetic controlled test'})
    if registry:write_once(run/'registry-image.json',{'image':IMAGE,'image_id':IID,'verified_by':'docker_pull_and_image_id'})
    return prepared,run


def task(i=0,band='small',split='development'):
    return {'task_id':f'mb20-{i}','repo':f'example/repo{i}','commit':'a'*40,'source_java':8,'target_java':17,'band':band,'split':split,'qualification':'PENDING','reason':'metadata_nominee'}


def test_full_fixture_admission_and_tamper(tmp_path,monkeypatch):
    t=task();p,r=prepare_fixture(tmp_path,t,monkeypatch)
    row=q.admission_row(t,p,r,tmp_path);assert row['qualification']=='QUALIFIED' and row['baseline_tests']==1 and row['positive_java17_control']
    (r/'baseline-java8/remote.json').write_text('{}');assert q.admission_row(t,p,r,tmp_path)['qualification']!='QUALIFIED'


def test_missing_registry_blocked(tmp_path,monkeypatch):
    t=task();p,r=prepare_fixture(tmp_path,t,monkeypatch,registry=False)
    assert q.admission_row(t,p,r,tmp_path)['qualification']!='QUALIFIED'


def test_changed_review_blocked(tmp_path,monkeypatch):
    t=task();p,r=prepare_fixture(tmp_path,t,monkeypatch);review=read(p/'review.json');review['notes']='edited after qualification';(p/'review.json').write_text(json.dumps(review))
    assert q.admission_row(t,p,r,tmp_path)['qualification']!='QUALIFIED'


def test_freeze_and_foundry(tmp_path,monkeypatch):
    tasks=[task(i,b,s) for i,(b,s) in enumerate((b,s) for b in q.BANDS for s in q.SPLITS)];rows=[]
    for t in tasks:
        p,r=prepare_fixture(tmp_path,t,monkeypatch);rows.append(q.admission_row(t,p,r,tmp_path))
    manifest={'metadata':{'dataset':DATASET,'revision':REVISION},'tasks':tasks};manifest['fingerprint']=fingerprint(manifest)
    path=tmp_path/'benchmarks/golden/mb-java-repository-v1.json'
    with pytest.raises(ValueError):q.freeze_golden(manifest,rows,path,root=tmp_path,approved=True)
    assert not path.exists()
    golden=q.freeze_golden(manifest,rows,path,root=tmp_path,per_stratum=1,approved=True)
    assert len(golden['tasks'])==6 and q.verify_golden_evidence(golden,tmp_path)
    projected=q.golden_projection(golden);assert all('original_test_identities' not in r and 'image' not in r and 'positive_java17_control' not in r for r in projected)
    assert q.load_qualified_task(golden,tasks[0]['task_id'],tmp_path)['workspace_policy'](tmp_path/'prepared'/tasks[0]['task_id']/'source')[0]
    from migration_agent_harness.systematic.foundry import jsonl
    upload=tmp_path/'golden.jsonl';h=jsonl(upload,projected)
    class Missing(Exception):status_code=404
    class Datasets:
        obj=None;uploads=0
        def get(self,**kw):
            if self.obj is None:raise Missing()
            return self.obj
        def upload_file(self,**kw):self.uploads+=1;self.obj=SimpleNamespace(id='mock-id');return self.obj
    ds=Datasets();proj=SimpleNamespace(datasets=ds);folder=tmp_path/'foundry'
    with pytest.raises(ValueError):q.register_golden(proj,golden,upload,folder,root=tmp_path,approved_sha256='bad')
    rec=q.register_golden(proj,golden,upload,folder,root=tmp_path,approved_sha256=h)
    assert rec['rows']==6 and ds.uploads==1
    assert q.register_golden(proj,golden,upload,folder,root=tmp_path,approved_sha256=h)==rec and ds.uploads==1
    with pytest.raises(ValueError):q.freeze_golden(manifest,[{**r,'image':BASE} if i==0 else r for i,r in enumerate(rows)],path,root=tmp_path,per_stratum=1,approved=True)
    (tmp_path/'runs'/tasks[0]['task_id']/'dependency_catalog.json').write_text('{}')
    with pytest.raises(ValueError):q.verify_golden_evidence(golden,tmp_path)


def test_network_gate(source,tmp_path):
    w,p=source
    with pytest.raises(ValueError):q.seed_cache(w,p,'fake','bridge',tmp_path,approval='APPROVED_ISOLATED_MAVEN_CENTRAL_ONLY')


def test_reserve_plan():
    rows=[{**task(i,'small','reserve'),'reason':'reserve'} for i in range(4)]
    m={'metadata':{},'tasks':rows};m['fingerprint']=fingerprint(m)
    a=q.expand_nomination(m,2);assert a['fingerprint']!=m['fingerprint'] and sum(r['split']=='frozen' for r in a['tasks'])==1
    assert all(r['split']=='reserve' for r in m['tasks']);assert a==q.expand_nomination(m,2)


def test_surefire_option_preserves_policy(source):
    w,p=source
    new=q.make_policy(w,{'archive_sha256':p['source_sha256'],'file_hashes':p['original_files'],'production_java':['src/main/java/A.java']},surefire=True)
    assert len(new['variants'])==3
    (w/'pom.xml').write_text(new['variants'][2]);assert q.workspace_policy(w,new)[0] and not q.workspace_policy(w,p)[0]
    assert '<artifactId>maven-surefire-plugin</artifactId>' in new['variants'][2] and '<version>3.2.5</version>' in new['variants'][2]


def test_dynamic_upgrade_rejected():
    with pytest.raises(ValueError):q.target_pom(POM,[{'groupId':'example','artifactId':'lib','from':'1.0','to':'LATEST'}])
