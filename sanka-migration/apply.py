"""Apply benchmark asset separation to the inspected Sanka feature-branch baseline."""
from pathlib import Path
import json
import shutil
import subprocess

BUNDLE = Path(__file__).resolve().parent
BASE = 'c0b824680362ce8afa9269485c65aa864ce0c31f'

def git(*args):
    return subprocess.check_output(['git', *args], text=True).strip()

root = Path(git('rev-parse', '--show-toplevel'))
if git('branch', '--show-current') != 'feature/sanka-migration':
    raise SystemExit('Switch to feature/sanka-migration first.')
if git('rev-parse', 'HEAD') != BASE:
    raise SystemExit('Branch has advanced beyond inspected baseline; review before applying.')
if git('status', '--porcelain'):
    raise SystemExit('Commit/stash existing changes first; use a clean checkout.')

moves = {
    'notebooks/01_benchmark_exploration.ipynb': 'migrationbench-archive/notebooks/01_benchmark_exploration.ipynb',
    'benchmarks/patches/migrationbench-java-home.patch': 'migrationbench-archive/benchmarks/patches/migrationbench-java-home.patch',
    'benchmarks/smoke/mb-java-001.json': 'migrationbench-archive/benchmarks/smoke/mb-java-001.json',
    'FOUNDATION_SETUP.md': 'humaneval-x/FOUNDATION_SETUP.md',
    'docs/research-and-findings.md': 'humaneval-x/research-and-findings.md',
    'tests/test_benchmark_foundation.py': 'humaneval-x/tests/test_benchmark_foundation.py',
}
for p in sorted((root/'notebooks').glob('*.ipynb')):
    rel = p.relative_to(root).as_posix()
    moves.setdefault(rel, 'humaneval-x/'+rel)
for folder in ('golden','security','smoke'):
    for p in sorted((root/'benchmarks'/folder).glob('*.json')):
        rel = p.relative_to(root).as_posix()
        moves.setdefault(rel, 'humaneval-x/'+rel)
for src,dst in moves.items():
    if not (root/src).is_file() or (root/dst).exists():
        raise SystemExit(f'Unexpected source/destination: {src} → {dst}')
for rel in ('sanka-migration','humaneval-x','migrationbench-archive','docs/repository-organization.md'):
    if (root/rel).exists():
        raise SystemExit(f'Destination already exists: {rel}')

# Work in the existing feature branch, preserving the original Git blobs/history.
for src,dst in moves.items():
    (root/dst).parent.mkdir(parents=True,exist_ok=True)
    subprocess.run(['git','mv','--',src,dst],cwd=root,check=True)

# Only update known path strings. Old artifact paths are intentionally untouched.
def lane_paths(s):
    for lane in ('golden','security','smoke'):
        s=s.replace(f'benchmarks/{lane}/',f'humaneval-x/benchmarks/{lane}/')
    s=s.replace('benchmarks/golden\'', 'humaneval-x/benchmarks/golden\'')
    s=s.replace('benchmarks/golden"', 'humaneval-x/benchmarks/golden"')
    s=s.replace('root / "benchmarks" / "smoke"', 'root / "humaneval-x" / "benchmarks" / "smoke"')
    s=s.replace('root / "notebooks" /', 'root / "humaneval-x" / "notebooks" /')
    s=s.replace('Save this notebook in `notebooks/`', 'Save this notebook in `humaneval-x/notebooks/`')
    return s

def write_text(p,s):
    p.write_text(s,encoding='utf-8',newline='\n')

for p in list((root/'src').rglob('*.py'))+list((root/'humaneval-x/tests').rglob('*.py')):
    before=p.read_text(encoding='utf-8'); after=lane_paths(before)
    if p.name=='config.py':
        # Root detection must not require a specific benchmark lane.
        after=after.replace("(parent/'humaneval-x/benchmarks/golden').is_dir()", "(parent/'src/migration_agent_harness').is_dir()")
    if after!=before: write_text(p,after)

for p in list((root/'humaneval-x/notebooks').glob('*.ipynb'))+list((root/'migrationbench-archive/notebooks').glob('*.ipynb')):
    data=json.loads(p.read_text(encoding='utf-8')); changed=False
    for cell in data['cells']:
        source=cell.get('source',[]); before=''.join(source) if isinstance(source,list) else source
        if p.name=='01_benchmark_exploration.ipynb':
            after=before.replace('root = Path.cwd()\n\nif root.name == "notebooks":\n    root = root.parent','root = next(p for p in [Path.cwd(), *Path.cwd().parents] if (p / "pyproject.toml").is_file())')
            after=after.replace('root / "benchmarks" / "smoke" / "mb-java-001.json"','root / "migrationbench-archive" / "benchmarks" / "smoke" / "mb-java-001.json"')
            after=after.replace('`02_function_migration.ipynb`','`../../humaneval-x/notebooks/02_function_migration.ipynb`')
        else: after=lane_paths(before)
        if after!=before:
            cell['source']=after.splitlines(keepends=True) if isinstance(source,list) else after
            changed=True
    if changed: write_text(p,json.dumps(data,ensure_ascii=False,indent=1)+'\n')

p=root/'humaneval-x/FOUNDATION_SETUP.md'; s=lane_paths(p.read_text(encoding='utf-8')); s=s.replace('tests/test_benchmark_foundation.py','humaneval-x/tests/test_benchmark_foundation.py');write_text(p,s)
p=root/'humaneval-x/research-and-findings.md'; s=p.read_text(encoding='utf-8'); s=s.replace('../notebooks/','notebooks/').replace('../benchmarks/','benchmarks/').replace('../FOUNDATION_SETUP.md','FOUNDATION_SETUP.md');write_text(p,s)
p=root/'README.md';s=p.read_text(encoding='utf-8');s=s.replace('docs/research-and-findings.md','humaneval-x/research-and-findings.md').replace('(FOUNDATION_SETUP.md)','(humaneval-x/FOUNDATION_SETUP.md)').replace('tests/test_benchmark_foundation.py','humaneval-x/tests/test_benchmark_foundation.py').replace('| `notebooks/` | Incremental experiments and learning labs |','| `humaneval-x/` | Function-level experiments, manifests and historical evidence documentation |').replace('| `benchmarks/` | Versioned datasets and evaluation manifests |','| `sanka-migration/` | Repository-level framework migration experiments |').replace('| `tests/` | Automated regression tests |','| `humaneval-x/tests/` | Existing function-level regression tests |');s+='\n## Benchmark lanes\n\n- [HumanEval-X](humaneval-x/README.md) — completed function-level milestone.\n- [Sanka migration](sanka-migration/README.md) — verified native reference and setup.\n- [Repository organization](docs/repository-organization.md) — ownership and shared-code boundaries.\n';write_text(p,s)
p=root/'.gitignore';write_text(p,p.read_text(encoding='utf-8')+'\n# Local Sanka checkouts and evidence\nsanka-migration/.local/\nsanka-migration/reports/\n')
for rel in ('sanka-migration/README.md','sanka-migration/scripts/bootstrap.sh','humaneval-x/README.md','docs/repository-organization.md'):
    target=root/rel;target.parent.mkdir(parents=True,exist_ok=True);shutil.copyfile(BUNDLE/rel,target)
(root/'migrationbench-archive/README.md').write_text('# MigrationBench historical exploration\n\nPreserved notebook 01 and two benchmark-specific assets inherited from the foundation. Active experiments remain on `feature/migrationbench`; that branch was not modified.\n',encoding='utf-8')
print('Applied layout and documented setup. No commit created. Run the offline regression suite and inspect git diff before committing.')
