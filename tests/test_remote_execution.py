"""Offline checks for protocol, transport, archive handling, and evidence."""
import base64
import hashlib
import importlib.util
import io
import json
from pathlib import Path
import threading
import zipfile
from http.server import ThreadingHTTPServer
from urllib.request import Request, urlopen
from urllib.error import HTTPError
import pytest

ROOT=Path(__file__).resolve().parents[1]

def load(name,path):
    spec=importlib.util.spec_from_file_location(name,path)
    module=importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module

client=load('mb18_client',ROOT/'src/migration_agent_harness/evaluation/azure_sessions.py')
worker=load('mb18_worker',ROOT/'infra/remote-execution/worker.py')

@pytest.fixture
def repo(tmp_path):
    p=tmp_path/'repo'; p.mkdir(); (p/'pom.xml').write_text('<project/>')
    (p/'src').mkdir(); (p/'src/X.java').write_text('class X {}')
    return p

def test_deterministic_snapshot_and_round_trip(repo,tmp_path):
    raw,h=client.snapshot(repo)
    assert client.snapshot(repo)==(raw,h)
    dest=tmp_path/'dest'; dest.mkdir(); worker.unpack(raw,dest)
    assert worker.hashes(dest)==h

def test_generated_artifact_rejected(repo):
    (repo/'target').mkdir()
    with pytest.raises(ValueError):client.snapshot(repo)

@pytest.mark.parametrize('name',['../outside','/absolute','a/../b','a\\b','target/X.class','.git/config'])
def test_unsafe_archive(name,tmp_path):
    buf=io.BytesIO()
    with zipfile.ZipFile(buf,'w') as z:z.writestr(name,'bad')
    with pytest.raises(ValueError):worker.unpack(buf.getvalue(),tmp_path)

def test_evidence_and_unsafe_filename(tmp_path):
    r={'reports':{'TEST-X.xml':base64.b64encode(b'<testsuite tests="1"><testcase classname="X" name="x"/></testsuite>').decode()},'classes':{'pkg/X.class':'cafebabe0000003d'}}
    reports,classes=client.materialize_evidence(r,tmp_path/'ok')
    assert (reports/'TEST-X.xml').is_file()
    assert (classes/'pkg/X.class').read_bytes()==bytes.fromhex('cafebabe0000003d')
    r['classes']['../X.class']='cafebabe0000003d'
    with pytest.raises(ValueError):client.materialize_evidence(r,tmp_path/'bad')

def test_classify_errors():
    assert client.classify_transport({'error':'azure_authorization'})==('ERROR','azure_authorization')
    def out(log,code=1,**extra):
        return {'file_hashes':{'a':'h'},'remote':{'before':{'a':'h'},'original_files_intact':True,'exit_code':code,'log':log,**extra}}
    assert client.classify_transport(out('could not resolve artifact in offline mode'))==('ERROR','offline_dependency_unavailable')
    assert client.classify_transport(out('compilation failure'))==('FAIL','maven_build_or_test_failure')
    assert client.classify_transport(out('',0))==('PASS','maven_completed_evidence_pending')
    assert client.classify_transport(out('',0,timed_out=True))==('ERROR','build_timeout')

def test_remote_sequence(repo,monkeypatch):
    x=client.AzureSessionExecutor('https://pool.region.azurecontainerapps.io',None)
    seen=[]
    def request(method,path,identifier,data=None,management=False):
        seen.append((method,path,identifier,management))
        if path=='/health':return {'protocol':client.PROTOCOL,'java_versions':[8,17]}
        if path=='/build':
            assert hashlib.sha256(base64.b64decode(data['archive'])).hexdigest()==data['archive_sha256']
            x.sent=data
            return {'state':'running','archive_sha256':data['archive_sha256']}
        if path=='/result':return {'state':'done','result':{'protocol':client.PROTOCOL,'java':17,'archive_sha256':x.sent['archive_sha256']}}
        assert management and path=='/.management/stopSession'
        return {}
    monkeypatch.setattr(x,'request',request)
    monkeypatch.setattr(client.time,'sleep',lambda _:None)
    out=x.execute(repo,17)
    assert out['session_stop']=='requested' and out['remote']['java']==17
    assert len({r[2] for r in seen})==1
    assert [r[1] for r in seen]==['/health','/build','/result','/.management/stopSession']

def test_no_post_retry_on_ambiguous_error(repo,monkeypatch):
    x=client.AzureSessionExecutor('https://pool.region.azurecontainerapps.io',None)
    seen=[]
    def request(method,path,identifier,data=None,management=False):
        seen.append(path)
        if path=='/health':return {'protocol':client.PROTOCOL,'java_versions':[8,17]}
        if path=='/build':raise client.RemoteError('azure_transport_error')
        return {}
    monkeypatch.setattr(x,'request',request)
    out=x.execute(repo,8)
    assert out['error']=='azure_transport_error'
    assert seen==['/health','/build','/.management/stopSession']

@pytest.mark.parametrize('endpoint',['http://pool.azurecontainerapps.io','https://example.com','https://pool.azurecontainerapps.io/path','https://pool.azurecontainerapps.io?x=y'])
def test_invalid_endpoint(endpoint):
    with pytest.raises(ValueError):client.AzureSessionExecutor(endpoint,None)

def test_local_worker_http_protocol(repo,monkeypatch):
    # Mock only the actual Maven subprocess work; exercise real HTTP routing and state.
    monkeypatch.setattr(worker,'run_build',lambda raw,java,expected:{'protocol':worker.PROTOCOL,'java':java,'archive_sha256':worker.digest(raw),'exit_code':0})
    server=ThreadingHTTPServer(('127.0.0.1',0),worker.Handler)
    server.lock=threading.Lock();server.state={'state':'empty'}
    thread=threading.Thread(target=server.serve_forever,daemon=True);thread.start()
    endpoint=f'http://127.0.0.1:{server.server_port}'
    raw,h=client.snapshot(repo)
    body=json.dumps({'archive':base64.b64encode(raw).decode(),'archive_sha256':worker.digest(raw),'java':17,'file_hashes':h}).encode()
    try:
        with urlopen(endpoint+'/health?identifier=demo') as r:assert json.load(r)['protocol']==worker.PROTOCOL
        with urlopen(Request(endpoint+'/build?identifier=demo',data=body,method='POST')) as r:assert r.status==202
        with urlopen(endpoint+'/result?identifier=demo') as r:assert json.load(r)['state']=='done'
        with pytest.raises(HTTPError) as exc:urlopen(Request(endpoint+'/build?identifier=demo',data=body,method='POST'))
        assert exc.value.code==409
    finally:
        server.shutdown();server.server_close();thread.join(timeout=2)
