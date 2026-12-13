"""Bounded remote Maven execution; no model or Docker dependency on caller."""
import base64
import hashlib
import io
import json
import time
from pathlib import Path, PurePosixPath
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode, urlsplit
from urllib.request import build_opener, HTTPRedirectHandler, Request
import uuid
import zipfile

PROTOCOL = 'mb18-v1'
MAX_RESPONSE = 8_000_000


def digest(data):
    return hashlib.sha256(data).hexdigest()


def snapshot(directory):
    """Stable archive of regular files; reject links and generated artifacts."""
    directory = Path(directory)
    files = {}
    buf = io.BytesIO()
    total = 0
    with zipfile.ZipFile(buf,'w',compression=zipfile.ZIP_DEFLATED) as z:
        for p in sorted(directory.rglob('*')):
            name = p.relative_to(directory).as_posix()
            if p.is_symlink() or (hasattr(p,'is_junction') and p.is_junction()):
                raise ValueError('Link or junction in snapshot')
            if any(x in ('.git','target') for x in PurePosixPath(name).parts):
                raise ValueError('Generated or Git file in snapshot')
            if not p.is_file():
                continue
            total += p.stat().st_size
            if total > 5_000_000 or len(files)>=500:
                raise ValueError('Snapshot limits exceeded')
            raw = p.read_bytes()
            files[name] = digest(raw)
            info=zipfile.ZipInfo(name,date_time=(1980,1,1,0,0,0))
            info.compress_type=zipfile.ZIP_DEFLATED
            z.writestr(info,raw)
    raw=buf.getvalue()
    if len(raw)>1_000_000 or 'pom.xml' not in files:
        raise ValueError('Invalid snapshot size or missing pom.xml')
    return raw,files


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self,*args,**kwargs):
        return None


class RemoteError(RuntimeError):
    def __init__(self,reason,status=None):
        super().__init__(reason)
        self.reason,self.status=reason,status


class AzureSessionExecutor:
    """One immutable snapshot / one isolated session / one fixed build.

    No retry of ambiguous POST. Poll reads only. Always attempt session stop.
    Caller owns policy and interpretation of returned evidence.
    """
    def __init__(self,endpoint,credential,*,request_timeout=60,deadline=600):
        u=urlsplit(endpoint)
        if (u.scheme!='https' or not u.hostname or not u.hostname.endswith('.azurecontainerapps.io')
            or u.username or u.password or u.query or u.fragment or u.path not in ('','/')
            or u.port not in (None,443)):
            raise ValueError('Expected HTTPS custom session pool management endpoint')
        self.endpoint=endpoint.rstrip('/')
        self.credential=credential
        self.request_timeout=request_timeout
        self.deadline=deadline
        self.opener=build_opener(NoRedirect())
        self._token=None

    def request(self,method,path,identifier,data=None,management=False):
        params={'identifier':identifier}
        if management:
            params['api-version']='2025-02-02-preview'
        url=self.endpoint+path+'?'+urlencode(params)
        try:
            if self._token is None or self._token.expires_on <= time.time()+120:
                self._token=self.credential.get_token('https://dynamicsessions.io/.default')
            token=self._token.token
        except Exception as exc:
            raise RemoteError('azure_authentication') from exc
        req=Request(url,data=None if data is None else json.dumps(data).encode(),method=method,
                    headers={'Authorization':'Bearer '+token,'Content-Type':'application/json'})
        try:
            with self.opener.open(req,timeout=self.request_timeout) as response:
                raw=response.read(MAX_RESPONSE+1)
                if len(raw)>MAX_RESPONSE:
                    raise RemoteError('response_too_large')
                # stopSession returns HTTP 200 with text/plain (not JSON).
                # Successful HTTP acknowledgement does not independently prove destruction.
                if management and path=='/.management/stopSession':
                    if response.status not in (200,204):
                        raise RemoteError('unexpected_stop_response',response.status)
                    return {}
                if management and not raw:
                    return {}
                return json.loads(raw)
        except HTTPError as exc:
            raise RemoteError('azure_authorization' if exc.code in (401,403) else 'azure_http_error',exc.code) from None
        except (URLError,TimeoutError,OSError) as exc:
            raise RemoteError('azure_transport_error') from exc
        except (ValueError,UnicodeError) as exc:
            raise RemoteError('invalid_remote_response') from exc

    def execute(self,directory,java):
        if type(java) is not int or java not in (8,17):
            raise ValueError('Java version must be 8 or 17')
        raw,files=snapshot(directory)
        checksum=digest(raw)
        identifier=uuid.uuid4().hex
        started=time.monotonic()
        out={'archive_sha256':checksum,'java':java,'file_hashes':files,
             'session_fingerprint':digest(identifier.encode()),'remote':None}
        try:
            # A harmless health request allocates the fresh session first.
            # Retry only transient startup/read errors, never a submitted build.
            for attempt in range(6):
                try:
                    health=self.request('GET','/health',identifier)
                    break
                except RemoteError as exc:
                    if attempt==5 or (exc.status not in (429,502,503,504) and exc.reason!='azure_transport_error'):
                        raise
                    time.sleep(5)
            if health.get('protocol')!=PROTOCOL or health.get('java_versions')!=[8,17]:
                raise RemoteError('worker_protocol_mismatch')
            ack=self.request('POST','/build',identifier,dict(java=java,archive_sha256=checksum,
                file_hashes=files,archive=base64.b64encode(raw).decode('ascii')))
            if ack.get('state')!='running' or ack.get('archive_sha256')!=checksum:
                raise RemoteError('invalid_build_acknowledgement')
            while time.monotonic()-started<self.deadline:
                time.sleep(3)
                try:
                    state=self.request('GET','/result',identifier)
                except RemoteError as exc:
                    if exc.status in (429,502,503,504) or exc.reason=='azure_transport_error':
                        continue
                    raise
                if state.get('state')=='done':
                    res=state.get('result',{})
                    if (res.get('protocol')!=PROTOCOL or res.get('archive_sha256')!=checksum
                        or res.get('java')!=java):
                        raise RemoteError('remote_evidence_mismatch')
                    out['remote']=res
                    break
                if state.get('state')!='running' or state.get('archive_sha256')!=checksum:
                    raise RemoteError('session_lost_or_wrong_build')
            else:
                raise RemoteError('remote_poll_timeout')
        except RemoteError as exc:
            out.update(error=exc.reason,http_status=exc.status)
        finally:
            try:
                self.request('POST','/.management/stopSession',identifier,management=True)
                out['session_stop']='requested'
            except RemoteError as exc:
                out['session_stop']='unconfirmed'
                out['stop_error']=exc.reason
            out['elapsed_seconds']=round(time.monotonic()-started,3)
        return out


def materialize_evidence(remote, directory):
    """Recreate only the evidence consumed by notebook 17's parsers.

    The class artifacts contain 8-byte headers, not complete class files.
    """
    directory=Path(directory)
    reports=directory/'surefire-reports'; classes=directory/'class-headers'
    reports.mkdir(parents=True,exist_ok=False); classes.mkdir(parents=True,exist_ok=False)
    total=0
    if len(remote['reports'])>500 or len(remote['classes'])>5000:
        raise ValueError('Evidence limits exceeded')
    for name,encoded in remote['reports'].items():
        if PurePosixPath(name).name!=name or '\\' in name or ':' in name or not name.startswith('TEST-') or not name.endswith('.xml'):
            raise ValueError('Invalid report filename')
        raw=base64.b64decode(encoded,validate=True)
        total+=len(raw)
        if total>2_000_000 or b'<!DOCTYPE' in raw.upper() or b'<!ENTITY' in raw.upper():
            raise ValueError('Unsafe report evidence')
        (reports/name).write_bytes(raw)
    for name,encoded in remote['classes'].items():
        p=PurePosixPath(name)
        if p.is_absolute() or '..' in p.parts or '\\' in name or ':' in name or p.suffix!='.class':
            raise ValueError('Invalid class filename')
        raw=bytes.fromhex(encoded)
        if len(raw)!=8 or raw[:4]!=bytes.fromhex('cafebabe'):
            raise ValueError('Invalid class header')
        dest=classes.joinpath(*p.parts)
        dest.parent.mkdir(parents=True,exist_ok=True)
        dest.write_bytes(raw)
    return reports,classes


def classify_transport(out):
    """Transport classification only. Test and bytecode gates are independent."""
    if out.get('error'):
        return 'ERROR',out['error']
    r=out.get('remote') or {}
    if r.get('worker_error'):
        return 'ERROR','remote_worker_error'
    if r.get('timed_out'):
        return 'ERROR','build_timeout'
    if r.get('before')!=out['file_hashes']:
        return 'ERROR','remote_snapshot_mismatch'
    if not r.get('original_files_intact'):
        return 'FAIL','build_modified_source_or_tests'
    if r.get('exit_code')==0:
        return 'PASS','maven_completed_evidence_pending'
    log=r.get('log','').lower()
    if any(x in log for x in ('offline mode','could not resolve','could not transfer','has not been downloaded')):
        return 'ERROR','offline_dependency_unavailable'
    if any(x in log for x in ('compilation failure','there are test failures','tests run:','compilation error')):
        return 'FAIL','maven_build_or_test_failure'
    return 'ERROR','unclassified_remote_build_failure'
