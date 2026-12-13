"""Offline policy diagnostics, evidence and budget regression tests."""
import asyncio
import hashlib
import json
from dataclasses import replace
from pathlib import Path
import pytest
from opentelemetry.sdk.trace import TracerProvider
from migration_agent_harness.controlled.controller import Budget, Observation, decide, execute_controlled
from migration_agent_harness.controlled.policy_checks import PolicyAwareChecker, pom_diagnostics, safe_snapshot
from migration_agent_harness.controlled.repository import file_hashes, workspace_policy, pom_policy, interpret, acceptance_gate
from migration_agent_harness.evaluation.azure_sessions import snapshot

POM='''<project xmlns="http://maven.apache.org/POM/4.0.0">
<modelVersion>4.0.0</modelVersion><parent><groupId>org.sonatype.oss</groupId><artifactId>oss-parent</artifactId><version>7</version></parent>
<dependencyManagement><dependencies><dependency><groupId>org.glassfish.jersey.core</groupId><artifactId>jersey-common</artifactId><version>2.25</version></dependency></dependencies></dependencyManagement>
<dependencies><dependency><groupId>javax.inject</groupId><artifactId>javax.inject</artifactId><version>1</version></dependency><dependency><groupId>org.glassfish.jersey.core</groupId><artifactId>jersey-common</artifactId><exclusions><exclusion><groupId>javax.inject</groupId><artifactId>javax.inject</artifactId></exclusion></exclusions></dependency></dependencies>
<build><plugins><plugin><artifactId>maven-compiler-plugin</artifactId><version>3.3</version><configuration><source>1.8</source><target>1.8</target></configuration></plugin><plugin><groupId>org.codehaus.mojo</groupId><artifactId>cobertura-maven-plugin</artifactId><version>2.7</version></plugin></plugins></build>
<reporting><plugins><plugin><groupId>org.codehaus.mojo</groupId><artifactId>cobertura-maven-plugin</artifactId><version>2.7</version></plugin></plugins></reporting>
</project>'''
APPROVED=POM.replace('3.3','3.11.0').replace('1.8','17').replace('2.25','2.35')
import re
BAD=re.sub(r'<parent>.*?</parent>','',APPROVED)


def test_precise_diagnostics():
    candidate=re.sub(r'<plugin><groupId>org.codehaus.mojo</groupId>.*?</plugin>','',BAD)
    candidate=re.sub(r'<exclusions>.*?</exclusions>','',candidate)
    assert not pom_policy(candidate,POM)
    violations=pom_diagnostics(candidate,POM)
    paths=[v['path'] for v in violations]
    assert '/project/parent' in paths
    assert any('/build/plugins/' in p and 'cobertura-maven-plugin' in p for p in paths)
    assert any('/reporting/plugins/' in p and 'cobertura-maven-plugin' in p for p in paths)
    assert any(p.endswith('/exclusions') for p in paths)
    assert not any(p.endswith('jersey-common/version') or 'maven-compiler-plugin' in p for p in paths)
    assert pom_policy(APPROVED,POM) and pom_diagnostics(APPROVED,POM)==[]

@pytest.mark.parametrize('candidate,code', [('<!DOCTYPE x>'+POM,'UNSAFE_XML'), ('<broken','INVALID_XML'), (APPROVED.replace('2.35','9.9'),'PROTECTED_VALUE_CHANGED'), (APPROVED.replace('</configuration>','<skip>true</skip></configuration>'),'UNAPPROVED_COMPILER_CONFIGURATION')])
def test_bad_xml(candidate,code):
    assert not pom_policy(candidate,POM)
    assert code in {v['code'] for v in pom_diagnostics(candidate,POM)}


def fixture(tmp_path):
    w=tmp_path/'workspace';w.mkdir();(w/'pom.xml').write_text(POM)
    (w/'test.txt').write_text('frozen')
    hashes=file_hashes(w);e=tmp_path/'evidence';e.mkdir();t={'calls':[]}
    provider=TracerProvider();tracer=provider.get_tracer('test')
    class Worker:
        def __init__(self):self.calls=[]
        def execute(self,stage,java):
            raw,files=snapshot(stage);fp=hashlib.sha256(raw).hexdigest();self.calls.append(fp)
            assert pom_policy((stage/'pom.xml').read_text(),POM)
            return {'archive_sha256':fp,'file_hashes':files,'elapsed_seconds':0.001,'session_stop':'requested','remote':{}}
    worker=Worker()
    def policy(stage):return workspace_policy(stage,hashes,[],POM)
    def parser(out,java,evidence,changed):return {'status':'PASS','reason':'fixture','seconds':0.001,'changed':changed}
    checker=PolicyAwareChecker(w,e,t,worker,policy,parser,lambda v,b:v,{},tracer,max_checks=2,original_pom=POM,max_policy_rejections=5,repeated_limit=2)
    return w,e,t,worker,checker,provider


def test_rejections_persist_and_do_not_consume_build_budget(tmp_path):
    w,e,t,worker,c,p=fixture(tmp_path)
    try:
        (w/'pom.xml').write_text(BAD)
        first=asyncio.run(c.check());second=asyncio.run(c.check());third=asyncio.run(c.check())
        assert first['status']==second['status']=='FAIL' and third['status']=='DENIED'
        assert third['reason']=='repeated_policy_violations' and c.policy_rejections==2 and c.used==0 and not worker.calls
        for i in (1,2,3):
            folder=e/f'check-{i}'
            assert {x.name for x in folder.iterdir()}>={'candidate.zip','snapshot.json','policy-verdict.json','pom.diff','verdict.json','feedback.json'}
            snap=json.loads((folder/'snapshot.json').read_text())
            assert hashlib.sha256((folder/'candidate.zip').read_bytes()).hexdigest()==snap['archive_sha256']
        (w/'pom.xml').write_text(APPROVED)
        assert asyncio.run(c.check())['status']=='PASS'
        assert c.used==1 and len(worker.calls)==1
        assert t['calls'][-1]['archive_sha256']==worker.calls[-1]
    finally:p.shutdown()


def test_policy_budget_across_turns_and_separate_remote_budget(tmp_path):
    w,e,t,worker,c,p=fixture(tmp_path)
    try:
        (w/'pom.xml').write_text(BAD)
        for _ in range(5):c.begin_turn();assert asyncio.run(c.check())['status']=='FAIL'
        c.begin_turn();assert asyncio.run(c.check())['reason']=='policy_budget_exhausted'
        assert c.policy_rejections==5 and c.used==0
        (w/'pom.xml').write_text(APPROVED)
        assert asyncio.run(c.check())['status']=='PASS'
        assert asyncio.run(c.check())['status']=='PASS'
        assert asyncio.run(c.check())['reason']=='build_budget_exhausted'
        assert len(worker.calls)==2
    finally:p.shutdown()


def test_unsafe_snapshot_fails_closed(tmp_path):
    w,e,t,worker,c,p=fixture(tmp_path)
    try:
        (w / 'link').symlink_to(
            tmp_path,
            target_is_directory=True
        )
        result=asyncio.run(c.check())
        assert result['status']=='ERROR' and not worker.calls
        assert not (e/'check-1/candidate.zip').exists()
        assert (e/'check-1/verdict.json').exists()
    except (OSError, NotImplementedError) as exc:
        pytest.skip(
            f"Symbolic link creation unavailable: {exc}"
        )
    finally:p.shutdown()


def test_protected_file_change_never_reaches_remote(tmp_path):
    w,e,t,worker,c,p=fixture(tmp_path)
    try:
        (w/'test.txt').write_text('modified')
        assert asyncio.run(c.check())['status']=='FAIL'
        assert not worker.calls and c.used==0
    finally:p.shutdown()


def test_outer_policy_repair_is_bounded():
    b=Budget();o=Observation('bad','FAIL','bad','workspace_policy',0,100,policy_ok=False,policy_repairable=True,policy_rejections=2)
    assert decide(o,b,elapsed=10,continuations=0,unchanged=0).reason=='repair_workspace_policy'
    for other in (replace(o,policy_repairable=False),replace(o,policy_rejections=5),replace(o,tokens=b.tokens)):
        assert decide(other,b,elapsed=10,continuations=0,unchanged=0).action=='STOP_FAIL'
    assert decide(o,b,elapsed=10,continuations=b.continuations,unchanged=0).action=='STOP_FAIL'
    assert decide(o,b,elapsed=10,continuations=0,unchanged=b.no_progress).action=='STOP_FAIL'
