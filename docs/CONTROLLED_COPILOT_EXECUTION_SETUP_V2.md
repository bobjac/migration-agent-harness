# Controlled Copilot execution — focused revision v2

Install into the existing notebook 19B repository. Review `git diff` and keep a copy/commit of v1 if desired. This patch replaces the notebook, `controlled/controller.py`, `controlled/live.py` and the simulated SDK test. It adds `controlled/policy_checks.py` and `tests/test_policy_aware_checks.py`. It does not replace `repository.py`, the original authoritative POM/workspace policy, the Azure executor, acceptance gate, telemetry configuration, dependency lock, infra templates or historical artifacts. If you have local changes in the replaced files, merge rather than discarding them.

## Offline first

```powershell
uv sync --locked
.\.venv\Scripts\Activate.ps1
$env:PYTHONPATH = Join-Path $PWD 'src'
python -m pytest tests/test_benchmark_foundation.py tests/test_remote_execution.py tests/test_observability.py tests/test_controlled_execution.py tests/test_controlled_live_adapter.py tests/test_policy_aware_checks.py -q
```

Expected from staging: 92 tests passed (81 prior tests, 11 new). Validation ran under Python 3.13.5 using staged copies of prior implementation bundles, not a live checkout of the user's unpublished 19B code. Repeat in the actual Python 3.12 environment. All 56 code cells also ran with live switches disabled. No cloud operations were performed in validation.

Open `notebooks/19b_controlled_copilot_execution.ipynb`, select the repository kernel, restart, then run the offline notebook with all live flags false. The new policy-aware layer is written out in the notebook. Its illustrative POM mutations are synthetic, not a reconstruction of the unpersisted v1 candidates.

## Recovery v2 only

Recreate the existing Azure session pool with `./infra/observability/recreate-pool.ps1` when ready. Use the same model and original notebook 19 partial candidate, not the invalid v1 recovery workspace. Set:

```python
PROFILE_NAME='gpt52'
RUN_PREFLIGHT=False
RUN_RECOVERY=True
RUN_FRESH=False
PUBLISH_TRACE=True
ALLOW_SOURCE_FETCH=False
FINISH_RESOURCES=False
PREFLIGHT_LABEL='19b-probe-gpt52-v1'
ATTEMPT_LABEL='19b-recovery-gpt52-v2'
RECOVERY_PARENT='copilot-remote-v3-gpt52'
RECOVERY_SHA256='32f1ee2a956ee708af3b8799da1f3cabd1731315beeeca705949f726ddde3c60'
BUDGET=Budget(seconds=1500,final_reserve=300,continuations=2,checks=5,tokens=400_000,estimated_usd=None,no_progress=2,policy_rejections=5,repeated_policy_limit=2)
```

A matching successful preflight receipt is automatically loaded from disk. The profile, runtime fingerprints and tool allowlist must still match. Run a new labeled preflight only if required. The original source and parent hashes, Azure configuration and independent acceptance checks remain enforced. The v2 attempt directory must not already exist.

## What changed

- Every admitted safe check stages an archive, validates archive paths and saves `candidate.zip`, `snapshot.json`, `pom.diff`, `policy-verdict.json`, `verdict.json` and `feedback.json`. Unsafe snapshots fail closed and do not get archived. The diagnostics compare protected XML elements by semantic keys, with a conservative fallback for unrecognized structural differences. The original validator is authoritative.
- Five static policy rejections and five remote development admissions are separate limits. The remote counter measures admitted attempts, not a guarantee of successful worker startup or actual Maven execution. The independent final evaluation remains separate.
- After two consecutive equivalent violations, later invalid checks in the same native turn are denied. A valid corrected candidate may still be built. The outer controller may ask for a bounded POM repair after the turn ends; unauthorized file changes are not eligible for that recovery. It cannot force-interrupt the SDK's inner loop. The total admitted diagnostic/check cap is 14 by default; later calls are denied without another snapshot. Time and observed-token budgets remain best effort.
- The notebook records the new policy counts separately and prints structured violations locally. No source, raw diff or final message is intentionally exported via telemetry.

## Review

Inspect `attempt.json`, `decision-*.json`, and `check-*/policy-verdict.json`, `feedback.json` and `pom.diff` under `artifacts/controlled-execution/mb-java-001/19b-recovery-gpt52-v2/`. Compare remote admissions, static rejections, turns, observed usage, elapsed time and independent verdict against v1. Model pricing remains unknown. A single run is not causal evidence for each individual change: diagnostics, budget separation and bounded policy continuation are bundled in this revision.

Do not start a fresh migration until reviewing recovery. Delete the Dynamic Sessions pool after the experiment to avoid idle charges; keep the image and supporting resources. Query Application Insights using the emitted trace ID to verify actual ingestion. Private Blob publication remains deferred.
