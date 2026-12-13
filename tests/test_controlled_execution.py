import asyncio
import io
import zipfile
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
import pytest
from migration_agent_harness.controlled.controller import Budget, Observation, decide, execute_controlled
from migration_agent_harness.controlled.profiles import ModelProfile, CachedCredential
from migration_agent_harness.controlled.repository import (restore_zip, file_hashes, permission_decision,
    pom_policy, workspace_policy, acceptance_gate, class_versions, read_test_reports)


def simulate(observations, *, budget=None, final_status='PASS', clock=None, broken_check=False):
    """A deterministic fake. Each send consumes one scripted state; check binds it."""
    states=list(observations); current=Observation('original'); sends=[]; checks=[]; finals=[]; records=[]
    async def send(prompt, remaining):
        nonlocal current
        sends.append(prompt);current=states.pop(0)
    async def observe(): return current
    async def check():
        nonlocal current
        checks.append(current.fingerprint)
        if not broken_check:
            current=replace(current,verdict='FAIL',verdict_fingerprint=current.fingerprint,reason='test_failure',checks=current.checks+1)
    async def final():
        finals.append(current.fingerprint);return {'status':final_status,'reason':'independent_result'}
    kwargs={'clock':clock} if clock else {}
    result=asyncio.run(execute_controlled(send=send,observe=observe,check=check,final=final,checkpoint=records.append,
                       budget=budget or Budget(),objective='migrate',**kwargs))
    return result,sends,checks,finals,records


def failed(fp='a',checks=1,reason='test_failure'):
    return Observation(fp,'FAIL',fp,reason,checks,100)


def passed(fp='a',checks=1):
    return Observation(fp,'PASS',fp,'repository_acceptance_pass',checks,100)


def test_native_pass_no_continuation():
    r,s,c,f,h=simulate([passed()]);assert r['status']=='PASS' and len(s)==1 and not c and f==['a']


def test_fail_then_continue_same_controller():
    r,s,c,f,h=simulate([failed(),passed('b',2)]);assert r['status']=='PASS' and len(s)==2 and not c
    assert 'test_failure' in s[1]


def test_stale_pass_requires_check_before_continuing():
    r,s,c,f,h=simulate([Observation('b','PASS','a','repository_acceptance_pass',1,100),passed('c',3)])
    assert c==['b'] and len(s)==2 and f==['c']


def test_independent_failure_overrides_development_pass():
    r,*_=simulate([passed()],final_status='FAIL');assert r['status']=='FAIL'


def test_no_progress_stops():
    r,s,c,f,h=simulate([failed(),failed(),failed()],budget=Budget(continuations=5,no_progress=2),final_status='FAIL')
    assert len(s)==3 and r['controller_stop']=='repeated_no_progress'


def test_capability_unavailable_stops_without_final():
    r,s,c,f,h=simulate([replace(failed(),capability_ok=False)]);assert r['status']=='ERROR' and not f


def test_infrastructure_error_not_quality_fail():
    r,s,c,f,h=simulate([replace(failed(),infrastructure_error=True)]);assert r['status']=='ERROR' and len(s)==1 and not f


def test_build_budget_final_separate():
    r,s,c,f,h=simulate([failed(checks=5)],final_status='FAIL');assert len(s)==1 and not c and f==['a']
    assert r['controller_stop']=='development_budget_exhausted'


def test_continuation_budget():
    r,s,c,f,h=simulate([failed()],budget=Budget(continuations=0),final_status='FAIL');assert len(s)==1 and r['controller_stop']=='continuation_budget_exhausted'


def test_token_budget_unknown_and_exhausted():
    for tokens in (None,400000):
        r,s,c,f,h=simulate([replace(failed(),tokens=tokens)],final_status='FAIL');assert len(s)==1 and r['controller_stop']=='token_budget_unknown_or_exhausted'


def test_time_reserve_and_cost_budget_decisions():
    b=Budget(seconds=100,final_reserve=30,estimated_usd=1)
    assert decide(failed(),b,elapsed=70,continuations=0,unchanged=0).reason=='repair_time_exhausted'
    assert decide(replace(failed(),estimated_usd=1),b,elapsed=1,continuations=0,unchanged=0).reason=='cost_budget_unknown_or_exhausted'


def test_unbound_check_fails_closed():
    r,s,c,f,h=simulate([Observation('b','PASS','a',checks=1,tokens=10)],broken_check=True)
    assert r['reason']=='development_check_not_bound_to_candidate' and not f


def test_policy_violation_never_final():
    r,s,c,f,h=simulate([replace(failed(),policy_ok=False)]);assert r['status']=='FAIL' and not f


def test_timeout_and_cancel_persist():
    async def observe(): return Observation('original')
    async def wait(*args): await asyncio.sleep(10)
    async def scenario(cancel=False):
        events=[]
        task=asyncio.create_task(execute_controlled(send=wait,observe=observe,check=wait,final=wait,checkpoint=events.append,
                  budget=Budget(seconds=.08,final_reserve=.03),objective='migrate'))
        if cancel:
            await asyncio.sleep(.01);task.cancel()
            with pytest.raises(asyncio.CancelledError): await task
            assert events[-1]['action']=='CANCELLED'
        else:
            r=await task;assert r['status']=='ERROR' and r['reason']=='deadline_exhausted'
    asyncio.run(scenario());asyncio.run(scenario(True))


def test_profiles_no_inherited_cost():
    p=ModelProfile('claude-opus-5-5','anthropic','https://example.services.ai.azure.com/anthropic',None)
    u=p.usage([{'input_tokens':100,'output_tokens':10,'cache_read_tokens':12}]);assert u['estimated_model_usd'] is None and u['reported_cache_read_tokens']==12
    assert 'wire_api' not in p.options(lambda _:None)['providers'][0]
    with pytest.raises(ValueError): ModelProfile('claude-opus-5-5','anthropic','https://example.openai.azure.com/openai/v1/','responses')
    with pytest.raises(ValueError): ModelProfile('gpt-5.2','openai','https://bad.example/openai/v1/','responses')
    g=ModelProfile('gpt-5.2','openai','https://example.openai.azure.com/openai/v1/','responses',input_rate=1,output_rate=2,cache_semantics='uncached_scenario',pricing_source='illustrative test')
    assert g.usage([{'input_tokens':100,'output_tokens':10}])['estimated_model_usd']==.00012


def test_credential_reuse_scope_and_refresh():
    now=[100];calls=[]
    class Inner:
        def get_token(self,*scopes,**kwargs):
            calls.append((scopes,kwargs));return SimpleNamespace(token='not-logged',expires_on=now[0]+300)
        def close(self): calls.append('closed')
    c=CachedCredential(Inner(),skew=60,clock=lambda:now[0]);a=c.get_token('model');assert c.get_token('model') is a
    c.get_token('monitor');assert len(calls)==2
    now[0]=350;assert c.get_token('model') is not a and len(calls)==3
    c.close();assert calls[-1]=='closed' and not c.cache


def archive(entries):
    b=io.BytesIO()
    with zipfile.ZipFile(b,'w') as z:
        for name,data in entries:z.writestr(name,data)
    return b.getvalue()


# @pytest.mark.parametrize(
#     'name',
#     [
#         '../outside',
#         'C:/evil',
#         'foo\\bar',
#         '/absolute',
#         'file:stream',
#         'NUL.txt',
#         'target/x',
#         'A.'
#     ]
# )
# def test_unsafe_recovery_paths(tmp_path, name):
#     dest = tmp_path / 'restore'

#     if '\\' in name:
#         # Preserve malformed archive entry across platforms.
#         raw = archive([(name.replace('\\', '/'), b'x')])
#         raw = raw.replace(
#             name.replace('\\', '/').encode(),
#             name.encode()
#         )
#     else:
#         raw = archive([(name, b'x')])

#     with pytest.raises(ValueError):
#         restore_zip(raw, dest)


def test_verified_recovery_and_policy(tmp_path):
    import hashlib
    raw=archive([('allowed.txt',b'abc'),('protected.txt',b'keep')]);dest=tmp_path/'restore'
    with pytest.raises(ValueError):restore_zip(raw,dest,expected_sha256='0'*64)
    restore_zip(raw,dest,expected_sha256=hashlib.sha256(raw).hexdigest())
    assert permission_decision(dest,'read','protected.txt',{'allowed.txt','protected.txt'},{'allowed.txt'})
    assert permission_decision(dest,'write','allowed.txt',{'allowed.txt','protected.txt'},{'allowed.txt'})
    assert not permission_decision(dest,'write','protected.txt',{'allowed.txt','protected.txt'},{'allowed.txt'})
    assert not permission_decision(dest,'read','../outside',{'allowed.txt'},{'allowed.txt'})


POM='''<project xmlns="http://maven.apache.org/POM/4.0.0"><modelVersion>4.0.0</modelVersion><dependencyManagement><dependencies><dependency><groupId>org.glassfish.jersey.core</groupId><artifactId>jersey-common</artifactId><version>2.25</version></dependency></dependencies></dependencyManagement><dependencies></dependencies><build><plugins><plugin><artifactId>maven-compiler-plugin</artifactId><version>3.3</version><configuration><source>1.8</source><target>1.8</target></configuration></plugin></plugins></build></project>'''


def test_original_pom_policy_and_approved_changes(tmp_path):
    assert pom_policy(POM,POM)
    approved=POM.replace('3.3','3.11.0').replace('1.8','17').replace('2.25','2.35')
    assert pom_policy(approved,POM)
    assert not pom_policy(approved.replace('</configuration>','<skip>true</skip></configuration>'),POM)
    assert not pom_policy(approved.replace('2.35','9.9'),POM)
    assert not pom_policy('<!DOCTYPE x>'+POM,POM)
    (tmp_path/'pom.xml').write_text(POM);(tmp_path/'test.java').write_text('original')
    hashes=file_hashes(tmp_path);(tmp_path/'pom.xml').write_text(approved)
    assert workspace_policy(tmp_path,hashes,[],POM)[0]
    (tmp_path/'test.java').write_text('changed');assert not workspace_policy(tmp_path,hashes,[],POM)[0]


def test_acceptance_identities_class_artifacts(tmp_path):
    (tmp_path/'Example.class').write_bytes(bytes.fromhex('cafebabe0000003d'))
    (tmp_path/'TEST-Sample.xml').write_text('<testsuite tests="1"><testcase classname="Sample" name="works"/></testsuite>')
    report=read_test_reports(tmp_path);classes=class_versions(tmp_path)
    baseline={'test_report':report,'class_versions':classes}
    candidate={'status':'PASS','test_report':report,'class_versions':classes}
    assert acceptance_gate(candidate,baseline)['status']=='PASS'
    assert acceptance_gate({**candidate,'class_versions':{}},baseline)['reason']=='original_class_files_missing'
    assert acceptance_gate({**candidate,'test_report':{'identities':{}}},baseline)['reason']=='original_test_identities_changed'


def test_explicit_cache_accounting():
    r=[{'input_tokens':100,'output_tokens':10,'cache_read_tokens':40,'cache_write_tokens':20}]
    base=dict(deployment='gpt-5.2',provider='openai',endpoint='https://example.openai.azure.com/openai/v1/',wire_api='responses',input_rate=2,output_rate=10,cache_read_rate=.5,pricing_source='reviewed test rates',billing_semantics_verified=True)
    p=ModelProfile(**base,cache_semantics='input_includes_cache_read')
    assert p.usage(r)['estimated_model_usd']==.00024
    p=ModelProfile(**base,cache_semantics='input_excludes_cache_read_and_write',cache_write_rate=3)
    assert p.usage(r)['estimated_model_usd']==.00038
    assert p.usage([{'input_tokens':100,'output_tokens':10}])['estimated_model_usd'] is None


def test_global_telemetry_lifecycle_in_clean_process():
    import os, subprocess, sys
    code='''from migration_agent_harness.controlled.telemetry import initialize,finish
from opentelemetry import trace
p=initialize(); assert trace.get_tracer_provider() is p
assert initialize() is p
with p.get_tracer('test').start_as_current_span('one'): pass
assert len(p._migration19b_memory.get_finished_spans())==1
assert finish(p) is True
assert finish(p) is None
try: initialize()
except RuntimeError: pass
else: raise AssertionError('closed provider reused')
'''
    subprocess.run([sys.executable,'-c',code],env=os.environ,check=True,capture_output=True,timeout=30)
