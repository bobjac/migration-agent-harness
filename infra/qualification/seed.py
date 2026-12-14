"""Run only inside a disposable, network-controlled preparation container.
No credentials, no host mounts. Input archives are data, not shell commands.
"""
import base64
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import tempfile
from worker import unpack


def main():
    request = json.loads(sys.stdin.readline())
    raw = base64.b64decode(request['archive'], validate=True)
    cache = Path('/work/m2')
    cache.mkdir(exist_ok=False)
    results = []
    with tempfile.TemporaryDirectory(dir='/work') as tmp:
        home = Path(tmp)/'home'; home.mkdir()
        settings = home/'settings.xml'
        settings.write_text('''<settings><mirrors><mirror><id>central</id><mirrorOf>*</mirrorOf><url>https://repo.maven.apache.org/maven2</url></mirror></mirrors></settings>''', encoding='utf-8')
        for index, variant in enumerate(request['variants']):
            source = Path(tmp)/str(index); source.mkdir()
            unpack(raw, source)
            (source/'pom.xml').write_text(variant['pom'], encoding='utf-8')
            jdk = '/opt/jdk8' if variant['java']==8 else '/opt/java/openjdk'
            env = {'PATH':jdk+'/bin:/usr/share/maven/bin:/usr/bin:/bin','JAVA_HOME':jdk,
                   'HOME':str(home),'LANG':'C.UTF-8','MAVEN_OPTS':'-Xmx1024m'}
            log = Path(tmp)/f'{index}.log'
            with log.open('wb') as stream:
                proc = subprocess.Popen(['/usr/share/maven/bin/mvn','-B','-ntp','-s',str(settings),
                    f'-Dmaven.repo.local={cache}','package'],cwd=source,env=env,
                    stdout=stream,stderr=subprocess.STDOUT,start_new_session=True)
                timeout=False
                try: proc.wait(timeout=360)
                except subprocess.TimeoutExpired: timeout=True
                finally:
                    try: os.killpg(proc.pid,signal.SIGKILL)
                    except ProcessLookupError: pass
                    proc.wait()
            with log.open('rb') as stream:
                stream.seek(max(0,log.stat().st_size-100_000))
                tail=stream.read().decode('utf-8',errors='replace')
            results.append({'index':index,'java':variant['java'],'exit_code':proc.returncode,'timed_out':timeout,'log':tail})
            if index==0 and (timeout or proc.returncode): break
    print(json.dumps(results))

if __name__=='__main__': main()
