# Migration Agent Harness

A reusable engineering and evaluation harness for AI-powered migration and modernization. Compare Microsoft Agent Framework (MAF), GitHub Copilot SDK and hybrid architectures using independent acceptance, performance, reliability, security and cost per accepted migration.

## Benchmark lanes

- [HumanEval-X](humaneval-x/README.md): completed Java-to-Python function-level milestone (80 tasks, four configurations).
- [Sanka migration](sanka-migration/README.md): active DRF-to-FastAPI repository-level experiments. Native Docker reference has passed; see [Notebook 16](sanka-migration/notebooks/16_sanka_benchmark_initialization.ipynb) for the pilot.
- [MigrationBench archive](migrationbench-archive/README.md): historical exploration; separate feature branch preserved.
- [Repository organization](docs/repository-organization.md): benchmark ownership and shared-code boundaries.

## Shared foundation

Python 3.12, uv, and the SDK versions in pyproject.toml. From the repository root, in the configured environment (PowerShell):

```powershell
$env:PYTHONPATH = Join-Path $PWD "src"
python -m pytest humaneval-x/tests/test_benchmark_foundation.py -q
python -m migration_agent_harness --help
```

See [HumanEval-X foundation setup](humaneval-x/FOUNDATION_SETUP.md) for replay and optional paid live smoke tests. Existing artifact paths remain readable for historical replay. The CLI currently implements HumanEval-X; it is not a Sanka runner.

Sanka's saved reference evaluation requires no model credentials or Azure resources. Follow its own setup guide; keep its upstream checkout on the evaluator side, outside candidate workspaces.

This is an experimental harness, not a production-ready migration platform. Keep generated artifacts, candidate workspaces and credentials out of Git. Benchmark-specific by default; share only after demonstrated reuse.
