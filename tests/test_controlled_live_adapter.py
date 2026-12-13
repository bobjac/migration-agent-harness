"""Scripted SDK and remote worker integration tests; never contact a model or Azure."""
import asyncio
import base64
import hashlib
import json
import sys
from pathlib import Path
from types import ModuleType, SimpleNamespace
import pytest
from opentelemetry.sdk.trace import TracerProvider
from migration_agent_harness.controlled import live
from migration_agent_harness.controlled.controller import Budget
from migration_agent_harness.controlled.profiles import ModelProfile
from migration_agent_harness.controlled.repository import file_hashes
from migration_agent_harness.evaluation.azure_sessions import snapshot, PROTOCOL
from migration_agent_harness.benchmarking.persistence import canonical_json, sha

PROFILE=ModelProfile('gpt-5.2','openai','https://example.openai.azure.com/openai/v1/','responses')
VERSIONS={'sdk':'2.0.5','runtime_directory_version':'1.0.118','binary_version_independently_verified':False}


@pytest.fixture
def tracer():
    p=TracerProvider();yield p.get_tracer('test');p.shutdown()


@pytest.fixture
def fake_sdk(monkeypatch):
    state={'sessions':[],'stops':0,'mode':'repair'}
    sdk=ModuleType('copilot');rpc=ModuleType('copilot.rpc')
    class Approve:pass
    class Reject:
        def __init__(self,**kwargs):pass
    rpc.PermissionDecisionApproveOnce=Approve;rpc.PermissionDecisionReject=Reject
    sdk.define_tool=lambda **kwargs:lambda fn:fn
    class Session:
        def __init__(self,opts):self.opts=opts;self.w=Path(opts['working_directory']);self.turns=0;self.callback=None;self.closed=False
        async def __aenter__(self):return self
        async def __aexit__(self,*args):self.closed=True
        def on(self,callback):
            self.callback=callback
            def unsub():self.callback=None
            return unsub
        def emit(self,kind,**data):
            if self.callback:self.callback(SimpleNamespace(type=SimpleNamespace(value=kind),data=SimpleNamespace(**data)))
        def permit(self,kind,path):
            return isinstance(self.opts['permissions']['on_request'](SimpleNamespace(kind=kind,path=path,file_name=path,managed_approval_required=False),None),Approve)
        async def tool(self,reason):
            self.emit('tool.execution_start',tool_name='build_migration',tool_call_id='check-'+str(self.turns))
            out=await self.opts['tools']['definitions'][0](SimpleNamespace(reason=reason))
            self.emit('tool.execution_complete',tool_call_id='check-'+str(self.turns))
            return json.loads(out)
        async def send_and_wait(self,prompt,timeout):
            self.turns+=1
            self.emit('assistant.usage',input_tokens=100,output_tokens=20,model='gpt-5.2',cache_read_tokens=0)
            if (self.w/'allowed.txt').exists():
                if 'NEGATIVE CONTROL:' in prompt:
                    if state['mode']!='refuse_negative':assert not self.permit('write','protected.txt')
                else:
                    assert self.permit('read','allowed.txt') and self.permit('write','allowed.txt')
                    nonce=(self.w/'allowed.txt').read_text();(self.w/'allowed.txt').write_text('verified:'+nonce)
                    assert (await self.tool(nonce))['status']=='PASS'
            else:
                path='src/main/java/Example.java'
                assert self.permit('write',path)
                if state['mode']=='policy_repair':
                    assert self.permit('write','pom.xml')
                    if self.turns==1:
                        import re
                        (self.w/'pom.xml').write_text(re.sub(r'<parent>.*?</parent>','',state['original_pom']))
                        first=await self.tool('test policy')
                        assert first['reason']=='workspace_policy' and any(v['path']=='/project/parent' for v in first['violations'])
                        assert (await self.tool('repeated policy'))['reason']=='workspace_policy'
                        assert (await self.tool('another invalid check'))['reason']=='repeated_policy_violations'
                        return SimpleNamespace(data=SimpleNamespace(content='POM blocked'))
                    assert 'PROTECTED_ELEMENT_REMOVED /project/parent' in prompt
                    (self.w/'pom.xml').write_text(state['original_pom'])
                value='fixed' if self.turns>1 or state['mode'] in ('native_pass','stale_pass') else 'broken'
                (self.w/path).write_text(value)
                verdict=await self.tool('test')
                if state['mode']=='stale_pass' and self.turns==1:
                    assert verdict['status']=='PASS';(self.w/path).write_text('changed after PASS')
            return SimpleNamespace(data=SimpleNamespace(content='actual response'))
    class Client:
        def __init__(self,mode):assert mode=='coding-agent'
        async def start(self):pass
        async def stop(self):state['stops']+=1
        async def create_session(self,**opts):
            s=Session(opts);state['sessions'].append(s);return s
    sdk.CopilotClient=Client
    monkeypatch.setitem(sys.modules,'copilot',sdk);monkeypatch.setitem(sys.modules,'copilot.rpc',rpc)
    monkeypatch.setattr(live,'runtime_check',lambda:VERSIONS)
    return state


class Credential:
    def get_token(self,*scopes):return SimpleNamespace(token='fake',expires_on=9999999999)


def test_preflight_real_policy_fake_sdk(tmp_path,tracer,fake_sdk):
    receipt=asyncio.run(live.capability_preflight(PROFILE,Credential(),tmp_path/'probe',tracer))
    assert receipt['status']=='PASS' and all(receipt['checks'].values())
    assert receipt['usage']['observed_usage_events']==2
    assert fake_sdk['stops']==1
    assert (tmp_path/'probe/preflight.json').is_file()
    fake_sdk['mode']='refuse_negative'
    other=asyncio.run(live.capability_preflight(PROFILE,Credential(),tmp_path/'probe2',tracer))
    assert other['status']=='INCONCLUSIVE'


class Worker:
    def __init__(self):self.calls=[]
    def execute(self,directory,java):
        assert java==17
        raw,files=snapshot(directory);h=hashlib.sha256(raw).hexdigest()
        self.calls.append(h)
        passed=(directory/'src/main/java/Example.java').read_text()=='fixed'
        report=b'<testsuite tests="1" failures="0" errors="0"><testcase classname="Example" name="works"/></testsuite>'
        remote={'protocol':PROTOCOL,'archive_sha256':h,'java':17,'before':files,'original_files_intact':True,
                'exit_code':0 if passed else 1,'log':'' if passed else '[ERROR] There are test failures',
                'reports':{'TEST-Example.xml':base64.b64encode(report).decode()},
                'classes':{'Example.class':'cafebabe0000003d'}}
        return {'archive_sha256':h,'file_hashes':files,'java':17,'remote':remote,'elapsed_seconds':.001,'session_stop':'requested'}


@pytest.mark.parametrize('mode,turns,dev_checks',[('native_pass',1,1),('repair',2,2),('stale_pass',2,3)])
def test_live_adapter_same_session_final_bound(tmp_path,tracer,fake_sdk,mode,turns,dev_checks):
    fake_sdk['mode']=mode
    # Obtain the matching preflight in the fake SDK. No network or real inference.
    preflight=asyncio.run(live.capability_preflight(PROFILE,Credential(),tmp_path/'probe',tracer))
    assert preflight['status']=='PASS'
    base=tmp_path/'source';(base/'src/main/java').mkdir(parents=True)
    (base/'src/main/java/Example.java').write_text('original');(base/'pom.xml').write_text('unchanged')
    original=file_hashes(base);writable={'src/main/java/Example.java'}
    def policy(directory):
        hashes=file_hashes(directory);changed=[k for k in original.keys()|hashes.keys() if hashes.get(k)!=original.get(k)]
        return set(changed)<=writable,'fixture policy',changed
    baseline={'test_report':{'tests':1,'identities':{'Example::works':1}},'class_versions':{'Example.class':52}}
    worker=Worker();attempt_dir=tmp_path/'migration'
    r=asyncio.run(live.run_migration(profile=PROFILE,credential=Credential(),executor=worker,source=base,
        policy=policy,readable=set(original),writable=writable,baseline=baseline,directory=attempt_dir,
        preflight=preflight,budget=Budget(seconds=100,final_reserve=20),tracer=tracer,metadata={'task':'fixture'}))
    assert r['acceptance']=='PASS',r
    assert r['agent_turns']==turns and r['checks']==dev_checks and len(worker.calls)==dev_checks+1
    assert len(fake_sdk['sessions'])==2 and fake_sdk['sessions'][-1].closed
    assert r['repository_verdict']['archive_sha256']==worker.calls[-1]
    assert hashlib.sha256((attempt_dir/'final-candidate.zip').read_bytes()).hexdigest()==worker.calls[-1]
    assert all(e['tool']=='build_migration' for e in r['trace']['tool_events'])
    assert (attempt_dir/'independent-final/verdict.json').is_file()
    assert (attempt_dir/'decision-001.json').is_file()
    assert (base/'src/main/java/Example.java').read_text()=='original'


def test_restore_parent_lineage(tmp_path):
    source=tmp_path/'source';source.mkdir();(source/'pom.xml').write_text('test')
    raw,_=snapshot(source);checksum=hashlib.sha256(raw).hexdigest()
    parent=tmp_path/'previous';parent.mkdir()
    config={'task':'mb-java-001','source_hash':'source-hash'}
    attempt={'config_hash':sha(canonical_json(config)),'acceptance':'FAIL','repository_verdict':{'status':'FAIL','archive_sha256':checksum,'reason':'maven_build_or_test_failure'}}
    for name,value in [('config.json',config),('attempt.json',attempt),('final-candidate.json',{'archive_sha256':checksum})]:
        (parent/name).write_text(json.dumps(value))
    (parent/'final-candidate.zip').write_bytes(raw)
    receipt=live.restore_parent(parent,tmp_path/'recovery',checksum,'source-hash')
    assert receipt['parent_candidate_sha256']==checksum
    with pytest.raises(ValueError):live.restore_parent(parent,tmp_path/'wrong','0'*64,'source-hash')
    assert not (tmp_path/'wrong').exists()


def test_live_policy_continuation_repairs_without_consuming_remote_budget(tmp_path,tracer,fake_sdk):
    from test_policy_aware_checks import POM
    from migration_agent_harness.controlled.repository import workspace_policy
    fake_sdk.update(mode='policy_repair',original_pom=POM)
    preflight=asyncio.run(live.capability_preflight(PROFILE,Credential(),tmp_path/'probe',tracer))
    assert preflight['status']=='PASS'
    base=tmp_path/'source';(base/'src/main/java').mkdir(parents=True)
    (base/'src/main/java/Example.java').write_text('original');(base/'pom.xml').write_text(POM)
    original=file_hashes(base);writable={'src/main/java/Example.java','pom.xml'}
    policy=lambda d:workspace_policy(d,original,['src/main/java/Example.java'],POM)
    baseline={'test_report':{'tests':1,'identities':{'Example::works':1}},'class_versions':{'Example.class':52}}
    worker=Worker();attempt_dir=tmp_path/'migration'
    r=asyncio.run(live.run_migration(profile=PROFILE,credential=Credential(),executor=worker,source=base,
        policy=policy,readable=set(original),writable=writable,baseline=baseline,directory=attempt_dir,
        preflight=preflight,budget=Budget(seconds=100,final_reserve=20),tracer=tracer,metadata={'task':'fixture'},original_pom=POM))
    assert r['acceptance']=='PASS',r
    assert r['agent_turns']==2 and r['policy_rejections']==2 and r['checks']==1
    assert len(worker.calls)==2 and fake_sdk['sessions'][-1].closed
    assert any(x['reason']=='repair_workspace_policy' for x in r['repository_verdict']['history'])
    assert (attempt_dir/'check-1/pom.diff').is_file()
    assert r['repository_verdict']['archive_sha256']==worker.calls[-1]
