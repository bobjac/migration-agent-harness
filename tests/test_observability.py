"""Offline regression tests; no Azure credentials, Docker or model calls."""
import asyncio
import hashlib
import io
import json
import sys
import time
import types
import zipfile
from pathlib import Path
from types import SimpleNamespace
import pytest
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from migration_agent_harness.observability.evidence import bundle, verify_bundle, publish, digest
from migration_agent_harness.observability.telemetry import historical, usage_summary, measured
from migration_agent_harness.evaluation.azure_sessions import AzureSessionExecutor, RemoteError, snapshot
from migration_agent_harness.evaluation.remote_checks import RemoteBuildChecker


@pytest.fixture
def tracer():
    p=TracerProvider(); ex=InMemorySpanExporter(); p.add_span_processor(SimpleSpanProcessor(ex))
    yield p.get_tracer('test'),ex
    p.shutdown()


@pytest.fixture
def repo(tmp_path):
    p=tmp_path/'repo';p.mkdir();(p/'pom.xml').write_text('<project/>')
    return p


def test_deterministic_bundle(repo):
    files={'source/pom.xml':repo/'pom.xml'}
    raw,m=bundle(files)
    assert bundle(files)==(raw,m)
    assert verify_bundle(raw)==m
    assert m['source/pom.xml']['sha256']==digest((repo/'pom.xml').read_bytes())


@pytest.mark.parametrize('name',['../escape','/absolute','x\\y','x:y','manifest.json','.env'])
def test_bundle_unsafe_names(repo,name):
    with pytest.raises(ValueError): bundle({name:repo/'pom.xml'})


def test_bundle_tampering(repo):
    raw,_=bundle({'pom.xml':repo/'pom.xml'})
    out=io.BytesIO()
    with zipfile.ZipFile(io.BytesIO(raw)) as z,zipfile.ZipFile(out,'w') as target:
        for name in z.namelist():target.writestr(name,b'bad' if name=='pom.xml' else z.read(name))
    with pytest.raises(ValueError):verify_bundle(out.getvalue())


def test_blob_roundtrip_and_duplicate(repo,monkeypatch):
    class Exists(Exception):pass
    azure=types.ModuleType('azure');core=types.ModuleType('azure.core');exc=types.ModuleType('azure.core.exceptions');exc.ResourceExistsError=Exists
    for k,v in [('azure',azure),('azure.core',core),('azure.core.exceptions',exc)]:monkeypatch.setitem(sys.modules,k,v)
    class Blob:
        def __init__(self):self.raw=None; self.blob_name='test'
        def upload_blob(self,raw,overwrite,metadata):
            assert not overwrite and metadata['sha256']==digest(raw)
            if self.raw is not None:raise Exists()
            self.raw=raw
        def download_blob(self):return SimpleNamespace(readall=lambda:self.raw)
    blob=Blob();c=SimpleNamespace(get_blob_client=lambda name:blob)
    raw,_=bundle({'pom.xml':repo/'pom.xml'})
    assert publish(c,raw,'test')['verified']
    assert publish(c,raw,'test')['sha256']==digest(raw)
    blob.raw=b'tampered'
    with pytest.raises(ValueError):publish(c,raw,'test')


def test_historical_replay_has_no_invented_durations(tracer):
    t,ex=tracer
    old={'agent_seconds':408.71,'acceptance':'ERROR','input_tokens':100,'output_tokens':20,'estimated_model_usd':.01,'trace':{'model_invocations':27,'calls':[{'attempt':1,'status':'FAIL','seconds':26.406},{'attempt':2,'status':'PASS','seconds':18.309}]}}
    rows=[{'problem_id':i,'elapsed_seconds':15,'acceptance':'PASS'} for i in ('baseline','positive','negative','copilot-saved')]
    traceid=historical(t,old,rows,{'experiment.id':'run'})
    spans=ex.get_finished_spans(); assert len(spans)==5
    root=next(x for x in spans if x.name=='migration.evidence.replay')
    assert root.attributes['historical.agent_seconds']==408.71
    assert root.attributes['historical.model_calls']==27
    assert len(root.events)==2 and format(root.context.trace_id,'032x')==traceid
    assert all(s.context.trace_id==root.context.trace_id for s in spans)
    assert all(s.attributes['historical.seconds']==15 for s in spans if s is not root)


def test_usage_unknown_and_complete():
    t={'usage':[{'input_tokens':100,'output_tokens':20}],'model_invocations':1}
    assert usage_summary(t,1.75,14)['estimated_model_usd']==pytest.approx(.000455)
    t['usage'].append({'input_tokens':None,'output_tokens':20})
    assert usage_summary(t,1.75,14)['estimated_model_usd'] is None
    assert usage_summary({'usage':[]},1.75,14)['estimated_model_usd'] is None


def test_measured_does_not_export_exception_text(tracer):
    t,ex=tracer
    with pytest.raises(RuntimeError):
        with measured(t,'operation',{}):raise RuntimeError('secret-content')
    span=ex.get_finished_spans()[0]
    assert span.status.status_code.name=='ERROR' and not span.events and not span.status.description


def test_plain_text_stop_response(monkeypatch):
    x=AzureSessionExecutor('https://pool.region.azurecontainerapps.io',SimpleNamespace(get_token=lambda _:SimpleNamespace(token='test',expires_on=time.time()+600)))
    class Response:
        status=200
        def __enter__(self):return self
        def __exit__(self,*args):pass
        def read(self,n):return b'Session test in session pool pool stopped.'
    monkeypatch.setattr(x.opener,'open',lambda *a,**k:Response())
    assert x.request('POST','/.management/stopSession','test',management=True)=={}
    with pytest.raises(RemoteError,match='invalid_remote_response'):x.request('GET','/health','test')


def make_checker(repo,tmp_path,tracer,*,status='PASS',allowed=True,max_checks=1,mismatch=False):
    t,ex=tracer
    called=[]
    def execute(path,java):
        assert java==17 and path!=repo and (path/'pom.xml').is_file()
        raw,files=snapshot(path)
        called.append(path)
        assert (tmp_path/'evidence'/'check-1'/'candidate.zip').is_file()
        return {'archive_sha256':digest(raw) if not mismatch else 'wrong','file_hashes':files,'elapsed_seconds':1,'session_stop':'requested'}
    def policy(path):return allowed,'policy', ['pom.xml']
    def interpret(out,java,folder,changed):
        (folder/'maven.log').write_text('[ERROR] useful diagnostic')
        return {'status':status,'reason':'test_verdict','seconds':1,'test_report':{'tests':83},'class_versions':{'X.class':61}}
    check=RemoteBuildChecker(repo,tmp_path/'evidence',{'calls':[]},SimpleNamespace(execute=execute),policy,interpret,lambda a,b:a,{},t,max_checks)
    return check,called


def test_remote_checker_snapshot_budget_and_span(repo,tmp_path,tracer):
    c,calls=make_checker(repo,tmp_path,tracer)
    async def run():return await c.check(),await c.check()
    r,denied=asyncio.run(run())
    assert r['status']=='PASS' and denied['reason']=='build_budget_exhausted' and len(calls)==1
    assert r['tests']==83 and r['bytecode_versions']==[61]
    assert c.trace['calls'][0]['session_stop']=='requested'
    evidence=tmp_path/'evidence'/'check-1'
    assert digest((evidence/'candidate.zip').read_bytes())==json.loads((evidence/'snapshot.json').read_text())['archive_sha256']
    assert tracer[1].get_finished_spans()[0].attributes['evaluation.acceptance']=='PASS'


def test_remote_checker_policy_rejection(repo,tmp_path,tracer):
    c,calls=make_checker(repo,tmp_path,tracer,allowed=False)
    assert asyncio.run(c.check())['reason']=='workspace_policy' and not calls


def test_remote_checker_error_stops_further_builds(repo,tmp_path,tracer):
    c,calls=make_checker(repo,tmp_path,tracer,status='ERROR',max_checks=3)
    async def run():return await c.check(),await c.check()
    r,denied=asyncio.run(run())
    assert r['status']=='ERROR' and c.inconclusive and denied['reason']=='previous_infrastructure_error' and len(calls)==1


def test_remote_checker_archive_mismatch(repo,tmp_path,tracer):
    c,calls=make_checker(repo,tmp_path,tracer,mismatch=True)
    r=asyncio.run(c.check())
    assert r['status']=='ERROR' and r['reason']=='snapshot_changed' and c.inconclusive


def test_remote_checker_functional_feedback(repo,tmp_path,tracer):
    c,calls=make_checker(repo,tmp_path,tracer,status='FAIL')
    r=asyncio.run(c.check())
    assert r['status']=='FAIL' and '[ERROR] useful diagnostic' in r['feedback'] and not c.inconclusive
