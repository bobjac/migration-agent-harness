# Sanka Migration — reproducible native evaluator setup

Goal: reproduce an independent DRF → FastAPI reference evaluation before any agent development. [Upstream benchmark](https://github.com/sankaHQ/bench) · [Task catalog](https://github.com/sankaHQ/bench/blob/main/docs/task-catalog.md).

## Observed milestone (December 2026)

| Control | Runner | Observed result |
|---|---|---|
| drf-fastapi-001 / native-reference | Docker | status=passed, fully_migrated=true |
| drf-fastapi-001 / noop | local | status=failed, fully_migrated=false; exit 0 |
| drf-fastapi-001 / compatibility-bridge | local | status=failed, fully_migrated=false; exit 0 |

Zero model calls; no new Azure resources. These are reported terminal outcomes, not independently reviewed raw JSON. The upstream commit SHA, raw reports and Docker image identity have not yet been recorded here. Docker negative controls and the other tasks remain unverified. The bootstrap script consolidates the successful manual steps but has not been run end to end.

## Prerequisites

Windows with Ubuntu/WSL2, Docker Desktop running Linux containers and WSL integration enabled; Git and uv installed inside WSL; access to GitHub, the upstream GHCR image and approved Python package sources. uv can manage Python 3.12. With the observed Docker VMM bind-mount restriction, use a Windows-backed checkout under `/mnt/c` (or another allowed drive). No model credentials, Sanka CLI, Foundry or Azure resources are needed.

From PowerShell:

```powershell
wsl --list --verbose
wsl -d Ubuntu
```

In WSL check `git --version`, `uv --version`, `docker version`. Install missing tools via approved channels.

## Pin the upstream revision

From Shiva's successful Sanka checkout, not the harness:

```bash
git rev-parse HEAD
git diff -- pyproject.toml uv.lock > ../sanka-microsoft-feed.patch
```

Share the full SHA with collaborators. Do not assume upstream main is the tested revision. Retain the patch and original raw reports in approved storage; no need to commit upstream fixtures or generated evidence.

## One-command bootstrap

From the harness root in WSL, substitute the actual upstream SHA and a **new** Windows-backed destination:

```bash
bash sanka-migration/scripts/bootstrap.sh \
  <full-upstream-commit-sha> \
  /mnt/c/Users/<your-Windows-user>/agent-labs/sanka-bench \
  --microsoft-feed
```

The optional flag uses the Microsoft package feed proxy where approved. Omit it when the upstream public source is permitted and working. The script clones a pinned revision, checks that the feed change preserves the package name/version set, installs dependencies, validates and evaluates the native Docker reference. It refuses to reuse an existing directory. The upstream clone contains grading files and references: keep it evaluator-side, outside any agent workspace.

## Manual reproduction / troubleshooting

From a fresh pinned upstream checkout on a Windows drive, set `export UV_LINK_MODE=copy`. For environments requiring the approved Microsoft feed, add this once to upstream `pyproject.toml` (review existing index definitions first):

```toml
[[tool.uv.index]]
name = "microsoft"
url = "https://packagefeedproxy.microsoft.io/pypi/simple"
default = true
```

Save the original lock; run `uv lock --python 3.12`, compare package name/version pairs, and verify public artifact URLs are replaced. The bootstrap performs these checks. Then:

```bash
uv sync --frozen --python 3.12 --extra fixture --group dev
uv run --frozen sanka-bench validate
mkdir -p reports
uv run --frozen sanka-bench evaluate \
  --task tasks/drf-fastapi/drf-fastapi-001 \
  --candidate baselines/drf-fastapi-001/native-reference \
  --output reports/docker-reference.json
```

Expected: `native-reference: status=passed fully_migrated=true`. Inspect JSON as well; exit code zero alone is not acceptance. Use fresh output names for repeated experiments.

| Symptom | Resolution |
|---|---|
| TLS HandshakeFailure downloading attrs from files.pythonhosted.org | Approved feed; regenerate lock with unchanged package versions. |
| Hatchling build-system dependencies still use public PyPI | Persist index in pyproject.toml, which Docker copies. Changing the lock or exporting a WSL variable alone is insufficient. |
| Docker VMM rejects a WSL distro bind mount | Use Windows-backed checkout; recreate .venv, do not copy it. Set UV_LINK_MODE=copy. |
| No report JSON | Evaluation did not complete. Preserve logs and investigate infrastructure failure. |

Do not disable TLS, weaken isolation, or bypass corporate policy. If approved feed access fails, contact IT support.

## Negative controls

The two trusted upstream controls passed the local discrimination experiment. Reproduce in Docker next:

```bash
for name in noop compatibility-bridge; do
  uv run --frozen sanka-bench evaluate \
    --task tasks/drf-fastapi/drf-fastapi-001 \
    --candidate "baselines/drf-fastapi-001/$name" \
    --output "reports/docker-$name.json"
done
```

Expected: `status=failed fully_migrated=false` for both, even if process exit code is zero. Inspect hard-gate reasons; an infrastructure error is not successful discrimination. Add `--runner local` only for the trusted reference/control experiments, never for untrusted agent code.

## Evidence and next step

Preserve upstream SHA, environment patch, package versions, Docker image identity where available, tool versions, raw JSON and timestamps in local ignored artifacts. Keep references and grading data outside agent context. Public benchmark holdouts are not evidence of model-training isolation. Select/freeze two more tasks after reference checks, then implement MAF, Copilot SDK and hybrid independently. No generalized qualification pipeline.

## Start the pilot

After the native Docker reference succeeds, open [Notebook 16](notebooks/16_sanka_benchmark_initialization.ipynb). It uses the existing upstream checkout and generates a pinned pilot manifest only after all three references and both controls pass. No agent generation or Azure calls.
