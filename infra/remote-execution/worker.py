"""Single-build session API. No credentials, network downloads or arbitrary commands."""
import base64
import hashlib
import io
import json
import os
from pathlib import Path, PurePosixPath
import shutil
import signal
import stat
import subprocess
import tempfile
import threading
import time
import zipfile
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlsplit

MAX_ARCHIVE = 1_000_000
MAX_EXPANDED = 5_000_000
MAX_REQUEST = 1_500_000
MAX_LOG = 1_000_000
MAX_REPORTS = 2_000_000
BUILD_TIMEOUT = 240
PROTOCOL = 'mb18-v1'
JDKS = {8: '/opt/jdk8', 17: '/opt/java/openjdk'}


def digest(data):
    return hashlib.sha256(data).hexdigest()


def hashes(path):
    out = {}
    for p in sorted(path.rglob('*')):
        if p.is_symlink():
            raise ValueError('Symlink not allowed')
        if p.is_file():
            if p.stat().st_size > MAX_EXPANDED:
                raise ValueError('Oversized file')
            out[p.relative_to(path).as_posix()] = digest(p.read_bytes())
    return out


def unpack(raw, work):
    if len(raw) > MAX_ARCHIVE:
        raise ValueError('Archive too large')
    with zipfile.ZipFile(io.BytesIO(raw)) as z:
        entries = z.infolist()
        if len(entries) > 500 or sum(i.file_size for i in entries) > MAX_EXPANDED:
            raise ValueError('Archive limits exceeded')
        seen = set()
        for i in entries:
            p = PurePosixPath(i.filename)
            mode = i.external_attr >> 16
            if (not p.parts or p.is_absolute() or '..' in p.parts or '\\' in i.filename
                or ':' in i.filename or any(x in ('.git', 'target') for x in p.parts)
                or stat.S_ISLNK(mode) or i.filename in seen):
                raise ValueError('Unsafe archive entry')
            seen.add(i.filename)
            dest = work.joinpath(*p.parts)
            if i.is_dir():
                dest.mkdir(parents=True, exist_ok=True)
            else:
                dest.parent.mkdir(parents=True, exist_ok=True)
                with z.open(i) as src, dest.open('xb') as dst:
                    shutil.copyfileobj(src, dst)
    if not (work/'pom.xml').is_file():
        raise ValueError('Missing pom.xml')


def evidence(work):
    reports = {}
    total = 0
    for p in sorted((work/'target/surefire-reports').glob('TEST-*.xml')):
        if p.is_symlink() or p.stat().st_size > MAX_REPORTS:
            raise ValueError('Unsafe test report')
        raw = p.read_bytes()
        total += len(raw)
        if total > MAX_REPORTS:
            raise ValueError('Test reports too large')
        reports[p.name] = base64.b64encode(raw).decode('ascii')
    classes = {}
    folder = work/'target/classes'
    for p in sorted(folder.rglob('*.class')):
        if p.is_symlink() or len(classes) >= 5000:
            raise ValueError('Unsafe class evidence')
        with p.open('rb') as f:
            classes[p.relative_to(folder).as_posix()] = f.read(8).hex()
    return reports, classes


def run_build(raw, java, expected):
    start = time.monotonic()
    result = dict(protocol=PROTOCOL, archive_sha256=digest(raw), java=java)
    try:
        with tempfile.TemporaryDirectory(prefix='mb18-') as d:
            root = Path(d)
            work = root/'work'
            work.mkdir()
            unpack(raw, work)
            before = hashes(work)
            if before != expected:
                raise ValueError('Snapshot hash mismatch')
            # A fresh private cache prevents changes from leaking into subsequent sessions.
            cache = root/'m2'
            shutil.copytree('/opt/m2', cache)
            home = root/'home'
            home.mkdir()
            java_home = JDKS[java]
            env = dict(PATH=java_home+'/bin:/usr/share/maven/bin:/usr/bin:/bin',
                       JAVA_HOME=java_home, HOME=str(home), LANG='C.UTF-8',
                       MAVEN_OPTS='-Xmx1024m')
            cmd = ['/usr/share/maven/bin/mvn','-B','-ntp','-o',f'-Dmaven.repo.local={cache}','package']
            log = root/'maven.log'
            with log.open('wb') as stream:
                p = subprocess.Popen(cmd, cwd=work, env=env, stdout=stream,
                                     stderr=subprocess.STDOUT, start_new_session=True)
                timed_out = False
                try:
                    p.wait(timeout=BUILD_TIMEOUT)
                except subprocess.TimeoutExpired:
                    timed_out = True
                finally:
                    # Also stop descendants if Maven itself finished first.
                    try: os.killpg(p.pid, signal.SIGKILL)
                    except ProcessLookupError: pass
                    p.wait()
            size = log.stat().st_size
            with log.open('rb') as f:
                f.seek(max(0,size-MAX_LOG))
                result['log'] = f.read(MAX_LOG).decode('utf-8',errors='replace')
            result.update(exit_code=p.returncode, log_truncated=size>MAX_LOG,
                          timed_out=timed_out, before=before)
            after = hashes(work)
            result['original_files_intact'] = all(after.get(k)==v for k,v in before.items())
            if not timed_out and p.returncode == 0:
                result['reports'],result['classes'] = evidence(work)
    except Exception as exc:
        result['worker_error'] = type(exc).__name__ + ': ' + str(exc)[:300]
    result['seconds'] = round(time.monotonic()-start,3)
    return result


class Handler(BaseHTTPRequestHandler):
    # Avoid logging session identifiers and incoming Authorization headers.
    def log_message(self, *_):
        pass

    def reply(self, status, obj):
        body = json.dumps(obj, allow_nan=False).encode()
        self.send_response(status)
        self.send_header('Content-Type','application/json')
        self.send_header('Content-Length',str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        path = urlsplit(self.path).path
        if path == '/health':
            self.reply(200, {'protocol':PROTOCOL,'java_versions':[8,17]})
        elif path == '/result':
            with self.server.lock:
                state = self.server.state.copy()
            self.reply(200,state)
        else:
            self.reply(404,{'error':'unknown_route'})

    def do_POST(self):
        if urlsplit(self.path).path != '/build':
            return self.reply(404,{'error':'unknown_route'})
        try:
            length = int(self.headers.get('Content-Length','0'))
            if not 0 < length <= MAX_REQUEST:
                return self.reply(413,{'error':'request_size'})
            data = json.loads(self.rfile.read(length))
            raw = base64.b64decode(data['archive'],validate=True)
            java = data['java']
            expected = data['file_hashes']
            if (type(java) is not int or java not in JDKS or len(raw)>MAX_ARCHIVE
                or digest(raw)!=data['archive_sha256'] or not isinstance(expected,dict)):
                raise ValueError('Invalid request')
        except (ValueError,KeyError,TypeError):
            return self.reply(400,{'error':'invalid_request'})
        with self.server.lock:
            if self.server.state['state'] != 'empty':
                return self.reply(409,{'error':'one_build_per_session'})
            self.server.state = {'state':'running','archive_sha256':digest(raw)}
        def work():
            res = run_build(raw,java,expected)
            with self.server.lock:
                self.server.state = {'state':'done','result':res}
        threading.Thread(target=work,daemon=True).start()
        self.reply(202,{'state':'running','archive_sha256':digest(raw)})


def serve(port=8080):
    server=ThreadingHTTPServer(('0.0.0.0',port),Handler)
    server.lock=threading.Lock()
    server.state={'state':'empty'}
    server.serve_forever()


if __name__=='__main__':
    serve()
