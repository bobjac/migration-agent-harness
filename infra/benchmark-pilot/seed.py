"""Build two pinned snapshots solely to acquire Maven dependencies.

Run only on an organization-approved disposable isolated host with externally
restricted Maven Central-only egress. No credentials or host mounts. Neither
source snapshot is copied into the final execution image.
"""
import base64
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import tempfile
from worker import unpack, hashes, digest


def main():
    req = json.loads(sys.stdin.readline())
    builds = req['builds']
    if len(builds) != 2 or [b['java'] for b in builds] != [8, 17]:
        raise ValueError('Expected Java 8 original and Java 17 reference')
    cache = Path('/work/m2')
    cache.mkdir(exist_ok=False)
    results = []
    with tempfile.TemporaryDirectory(dir='/work') as temp:
        for i, item in enumerate(builds):
            root = Path(temp)/str(i); root.mkdir()
            source = root/'source'; source.mkdir()
            home = root/'home'; home.mkdir()
            raw = base64.b64decode(item['archive'], validate=True)
            if digest(raw) != item['archive_sha256']:
                raise ValueError('Acquisition archive hash mismatch')
            unpack(raw, source)
            if hashes(source) != item['file_hashes']:
                raise ValueError('Acquisition file hashes mismatch')
            settings = home/'settings.xml'
            settings.write_text('<settings><mirrors><mirror><id>central</id><mirrorOf>*</mirrorOf><url>https://repo.maven.apache.org/maven2</url></mirror></mirrors></settings>', encoding='utf-8')
            jdk = '/opt/jdk8' if item['java'] == 8 else '/opt/java/openjdk'
            env = {'PATH':jdk+'/bin:/usr/share/maven/bin:/usr/bin:/bin','JAVA_HOME':jdk,
                   'HOME':str(home),'LANG':'C.UTF-8','MAVEN_OPTS':'-Xmx1024m'}
            log = root/'maven.log'
            with log.open('wb') as stream:
                p = subprocess.Popen(['/usr/share/maven/bin/mvn','-B','-ntp','-s',str(settings),f'-Dmaven.repo.local={cache}','package'],
                    cwd=source,env=env,stdout=stream,stderr=subprocess.STDOUT,start_new_session=True)
                timed_out = False
                try: p.wait(timeout=360)
                except subprocess.TimeoutExpired: timed_out = True
                finally:
                    try: os.killpg(p.pid,signal.SIGKILL)
                    except ProcessLookupError: pass
                    p.wait()
            with log.open('rb') as f:
                f.seek(max(0,log.stat().st_size-100_000))
                tail = f.read().decode(errors='replace')
            results.append({'java':item['java'],'archive_sha256':item['archive_sha256'],
                            'exit_code':p.returncode,'timed_out':timed_out,'log':tail})
            if timed_out or p.returncode != 0:
                break
    print(json.dumps(results))

if __name__ == '__main__':
    main()
