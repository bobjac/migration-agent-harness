# Repository organization

One top-level lane per benchmark. Shared infrastructure lives outside benchmark lanes. Do not put benchmark-specific prompts, evaluator semantics, fixtures or notebooks in the shared layer.

- `humaneval-x/`: function migration notebooks, manifests, research, setup and tests.
- `sanka-migration/`: repository migration setup, scripts, notebooks, task selections and tests.
- `src/migration_agent_harness/`: installable Python package; separate lane-specific implementations into importable `humaneval_x` and `sanka_migration` subpackages as they evolve. Use underscores for Python package names, hyphens for top-level folders.
- `artifacts/`, `runs/`, `workspace/`: ignored generated evidence/workspaces. New runs use benchmark-specific subdirectories; preserve legacy evidence paths for replay.

## Ownership audit

The existing source package is not uniformly generic. The workload `workloads/humaneval_x.py`, `evaluation/docker.py` function evaluator, `FunctionCase`/`FunctionWorkload`, `FunctionCaseExecutor`, Java-to-Python prompts, `DevelopmentChecker`, the existing smoke/replay CLI, and parts of reporting/metrics are tied to HumanEval-X. Keep their current imports compatible until a tested extraction is ready. Persistence and cost accounting are promising shared components; inspect their assumptions before reuse. BenchmarkRunner injects a case executor but still has current arm defaults and row fields. Do not extend them speculatively just to appear generic.

The layout migration moves historical assets, updates known path references and leaves Python implementation modules in place to avoid unverified API changes. Notebook 01 includes earlier MigrationBench exploration; preserve it as historical material in `migrationbench-archive/` (with path-only updates), together with the two explicitly MigrationBench-specific manifest/patch files on this branch only. No change to the MigrationBench branch itself. The completed HumanEval-X milestone remains available at its original commit.

All new Sanka-specific assets belong in its lane or explicit Python subpackage. Build working MAF/Copilot/hybrid implementations before extracting genuinely common contracts.
