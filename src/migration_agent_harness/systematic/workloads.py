"""Read pinned public metadata and inspect repository structure without executing it."""
import csv
import re
import subprocess
import xml.etree.ElementTree as ET
from pathlib import Path
from .core import DATASET,REVISION,digest,fingerprint,nominate,qualification,read


def metadata(cache_only=True):
    # Notebook 16 used datasets.load_dataset(..., revision=REVISION), split=test.
    # Prefer its exact pinned metadata CSV; if missing, fail closed rather than load an unverified cached dataset.
    from huggingface_hub import snapshot_download
    try:
        folder=Path(snapshot_download(repo_id=DATASET,repo_type='dataset',revision=REVISION,allow_patterns=['*.csv','**/*.csv'],local_files_only=cache_only))
    except Exception:
        folder=None
    if folder is not None and folder.name==REVISION and len(list(folder.rglob('*.csv')))==1:
        path=next(folder.rglob('*.csv'))
        with path.open(encoding='utf-8-sig',newline='') as f:rows=list(csv.DictReader(f))
        byte_hash=digest(path.read_bytes()); representation='pinned_csv'
    else:
        # datasets may otherwise silently use a cached alternative config on network
        # failure. Require the actual revision from the pinned hub snapshot above
        # for publication; do not trust a fallback unverified cache. 
        raise FileNotFoundError('Pinned metadata CSV not available; inspect Notebook 16 cache or explicitly download the pinned snapshot')
    if len(rows)!=300:raise ValueError('Expected 300 rows at pinned selected revision')
    return rows,{'dataset':DATASET,'revision':REVISION,'metadata_sha256':byte_hash,'representation':representation,'rows':len(rows)}


def git(cache,*args,timeout=120):
    return subprocess.run(['git','-C',str(cache),*args],capture_output=True,check=True,timeout=timeout).stdout


def audit_source(task, cache, *, allow_fetch=False):
    """No checkout, build, Maven evaluation, or candidate execution.
    Inspect tracked paths and original root POM. A human still reviews plugins,
    dependency repositories, parent POMs and policies before executing builds.
    """
    cache=Path(cache);repo=task['repo'];commit=task['commit']
    if not re.fullmatch(r'[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+',repo) or any(p in ('.','..') for p in repo.split('/')) or not re.fullmatch('[0-9a-f]{40}',commit):raise ValueError('Unsafe source identity')
    url='https://github.com/'+repo
    if not cache.exists():
        if not allow_fetch:raise FileNotFoundError('Local source cache missing')
        cache.parent.mkdir(parents=True,exist_ok=True)
        subprocess.run(['git','clone','--no-checkout','--',url,str(cache)],check=True,timeout=300,capture_output=True)
    if git(cache,'remote','get-url','origin').decode().strip().removesuffix('.git')!=url:raise ValueError('Source remote mismatch')
    try:actual=git(cache,'rev-parse',commit+'^{commit}').decode().strip()
    except subprocess.CalledProcessError:
        if not allow_fetch:raise
        git(cache,'fetch','--no-tags','origin',commit,timeout=300)
        actual=git(cache,'rev-parse',commit+'^{commit}').decode().strip()
    if actual!=commit:raise ValueError('Source commit mismatch')
    raw=git(cache,'ls-tree','-r','-z',commit)
    names=[]; hazards=[]
    for e in raw.split(b'\0'):
        if not e:continue
        info,name=e.split(b'\t',1);mode,kind,obj=info.decode().split();path=name.decode('utf-8')
        if mode not in ('100644','100755'):hazards.append('non_regular_tracked_entry:'+path)
        if '\\' in path or ':' in path or '..' in path.split('/'):hazards.append('unsafe_path:'+path)
        names.append(path)
    if len({n.casefold() for n in names})!=len(names):hazards.append('case_colliding_paths')
    poms=[n for n in names if n=='pom.xml' or n.endswith('/pom.xml')]
    if poms!=['pom.xml']:hazards.append('not_single_root_pom')
    if any(n.startswith('.mvn/') for n in names):hazards.append('maven_extensions_or_config_review')
    if 'pom.xml' not in names:raise ValueError('Missing root POM')
    pom=git(cache,'show',commit+':pom.xml')
    if len(pom)>500_000 or re.search(rb'<!\s*(DOCTYPE|ENTITY)\b',pom,re.I):raise ValueError('Unsafe POM')
    tree=ET.fromstring(pom); ns={'m':'http://maven.apache.org/POM/4.0.0'}
    def deps(path):
        return [{k:d.findtext('m:'+k,namespaces=ns) for k in ('groupId','artifactId','version','scope')} for d in tree.findall(path,ns)]
    return dict(task_id=task['task_id'],commit=commit,tree_sha256=digest(raw),pom_sha256=digest(pom),tracked_files=len(names),production_java=[n for n in names if n.startswith('src/main/java/') and n.endswith('.java')],test_files=[n for n in names if n.startswith('src/test/')],poms=poms,dependencies=deps('m:dependencies/m:dependency'),managed_dependencies=deps('m:dependencyManagement/m:dependencies/m:dependency'),plugins=deps('m:build/m:plugins/m:plugin'),parent=deps('m:parent'),hazards=hazards,status='STATIC_INSPECTION_ONLY')


def admission(tasks, receipt_root):
    """Read reviewed qualification receipts. Do not execute any task from these rows.
    Receipt hashes are checked against local evidence files; a trusted reviewer
    must still attest that the evidence actually supports all required controls.
    """
    out=[]; receipt_root=Path(receipt_root)
    fields=('source','policy','dependency_catalog','baseline_evidence','negative_control_evidence','target_probe_evidence')
    for t in tasks:
        if t.get('split') not in ('development','frozen'):continue
        folder=receipt_root/t['task_id']; path=folder/'receipt.json'
        if not path.exists():status,reason=qualification(t,None)
        else:
            r=read(path); status,reason=qualification(t,r)
            if status=='QUALIFIED':
                for f in fields:
                    p=folder/(f+'.json')
                    if not p.is_file() or digest(p.read_bytes())!=r[f+'_sha256']:
                        status,reason='PENDING','missing_or_mismatched_'+f;break
        out.append({**t,'qualification':status,'reason':reason})
    return out
