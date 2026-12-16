# Sanka harness foundation (Notebook 20)

This additive package builds on `feature/sanka-migration` at commit `30b5bae706fddcc70e21aec8f7f50b1eaf0bab87`. Notebooks 16–19, the pilot manifest, the historical HumanEval-X lane and the root package remain unchanged. No new dependency or cloud resource is needed. It is a Sanka-lane foundation, not a generic migration benchmark platform.

## Start here

Extract the ZIP at the harness repository root (it contains `sanka-migration/…` paths). Use the existing Python 3.12 kernel. Open `sanka-migration/notebooks/20_shared_harness_and_telemetry.ipynb`. Execute the cells in order. The notebook is model-free: it runs offline tests, inventories old evidence, verifies the pinned development task, and demonstrates a mocked timeout with a frozen artifact. The last cell can optionally regrade an existing historical candidate in Docker without invoking a model. The mock is never submitted to the real grader.

To run tests separately from PowerShell at the root:

```powershell
$env:PYTHONPATH = Join-Path $PWD 'sanka-migration/src'
python -m pytest sanka-migration/tests/test_foundation.py -q
```

Use the existing working Sanka checkout. If its path cannot be discovered, set `SANKA_BENCH_ROOT` to its absolute WSL path in the environment visible to the kernel. For Windows-backed Git mode-only changes, inspect `git diff --summary` and `git diff --name-only HEAD` first. When they are truly mode-only, the previously successful fix is:

```bash
cd /mnt/c/Users/<user>/agent-labs/sanka-bench
git config --local core.filemode false
```

No code modifies your Git settings, lock file, Docker config, or Azure resources. Do not suppress actual content changes or weaken isolation.

## Module map and usage

| Module | Job |
|---|---|
| `contracts.py` | Pinned pilot, task identity, proposed budgets, JSON/digest utilities |
| `environment.py` | Trusted WSL/Linux command execution, pinned source extraction, evaluator identity checks |
| `workspace.py` | Source immutability, bounded tools, static diagnostics, audit of stopped native sandbox exports |
| `candidate.py` | Sanka-native overlay format, candidate digest, bounded transfer and copy |
| `runner.py` | One generation attempt, monotonic deadline, execution/artifact status, sealing and adapter interface |
| `evaluator.py` | Independent Docker grade, immutable evaluation-attempt IDs, same-candidate retry, hard-gate classification |
| `telemetry.py` | Event/usage journals, stage timings, explicit accounting semantics, cost and cohort accounting |
| `history.py` | Read-only legacy artifact consolidation and verified candidate import |

The proposed policy uses `claude-opus-5-5`, 900 seconds overall generation, 40 controlled repository tool attempts and a 1900-second host evaluator CLI timeout. `requested_reasoning_effort=medium` is a requested experiment setting; a later adapter must explicitly apply it where supported, record effective/unknown, and use the remaining global deadline. These are development starting points, not fixed production limits, matched compute, or a hard spend cap. Native tool counts may not be directly comparable to controlled tool attempts. Model and tool-event instrumentation will be completed in each native adapter.

```python
# Trusted orchestrator example (adapter supplied by a later notebook).
run = prepare_run(base, pilot=pilot, task=task, source=source, policy=policy,
                  architecture="maf-native", revision=harness_commit,
                  evaluator_identity=identity, environment_patch=patch,
                  runtime_config={"sdk_version": "...", "reasoning_effort_effective": None})
result = await run_generation(run, adapter, expected_stages=["execute"])
# A safely frozen artifact can be graded even if execution timed out.
if result.candidate is not None:
    grade = evaluate_candidate(env, task, result.candidate, run.root,
                               expected_identity=identity, generation_id=run.run_id)
```

Adapters are trusted Python code, not model-visible APIs. They receive the context, log stage/model usage, call the SDK and enforce SDK-specific deadlines and cleanup. For a future native coding sandbox, export the stopped source tree and call `ctx.admit_native_workspace(exported_workspace)`. The audit checks unchanged originals, allowed filenames, links, encoding and size; invalid exports are never admitted. This is **not** an OS sandbox. The native runtime must run with appropriate filesystem, network, process and credential isolation; that is Notebook 21's work. A native adapter must stop writers before export, and must not give the agent access to the trusted environment/evaluator objects. The existing root `target_*.py` overlay policy is intentionally narrow and will need requalification if a later migration task requires additional change types.

## Evidence model

Each new generation gets a unique `artifacts/sanka-migration/v2/<run-id>/` (the caller supplies `base`):

```text
run.json                         # task, policy, runtime config, provenance
live-attempt.started.json         # exclusive generation marker
workspace/                        # source and generated modules
candidate/                        # frozen Sanka overlay; verified by digest
candidate-frozen.json
generation.json                   # execution and artifact status; not a grade
events.jsonl / usage.jsonl         # append-only, single-process journals
tool-log.json
environment.patch
evaluations/eval-<id>/
  started.json                    # generation ID, candidate digest, retry_of
  stdout.log / stderr.log         # or timeout/command logs
  result.json                     # raw independent report, if available
  evaluation.json                 # validated verdict, timing phases, errors
```

An evaluation error can be retried using the same candidate and a new evaluation ID (`retry_of=previous_id`); never call the generation adapter again merely because Docker timed out. The runner verifies the same task/candidate/identity. Old evaluation files remain intact. Do not retry concurrently after a WSL/CLI timeout until the old remote process has stopped. No automatic recovery, hard process kill, crash-resume or durable MAF workflow is implemented yet. Files are immutable by convention and hash-verified, not tamper-proof or a transactional database. A process crash can leave started records or partial JSON; retain them as inconclusive.

The evaluator preflight and postflight verify the pinned task digest, candidate digest and approved environment identity. The CLI uses Sanka's default Docker runner, never `--runner local` for generated code. Expensive optional full-tree image inspection is disabled by default because it previously timed out at 180 seconds; Sanka still prepares its own image. Set `observe_evaluator_image=True` only when needed; observation failures are logged separately. This means image ID is normally unknown, not that image identities are guaranteed identical. Evaluator time in v2 is the actual CLI duration (including upstream image preparation); pre/postflight and transport have separate timings. Do not directly compare it to historical notebook timing without this caveat.

## Usage and economics

MAF response aggregates and Copilot `assistant.usage` events are observations of different scope. Preserve requested/reported model, stage, scope, input/output/cache read/cache write/reasoning fields and completeness. Some pinned SDK observations lack cache-write and reasoning fields; those remain `None`. Do not add aggregate and child observations together. Do not infer whether input includes cache reads from the numeric values. `aggregate_usage()` reports observed totals, known subtotals, missing stages/counters and coverage. `PriceCard` requires an explicit model and rate basis. `price_observations()` refuses pricing when cache semantics, billable output or coverage are unknown, or reported model differs. It can estimate a supplied, reconciled pricing scenario; it does not query Foundry billing or verify current prices. No historical Claude costs are invented. Reconcile provider usage and rates before comparing economics.

`cohort_economics()` counts unique generation attempts, includes failed/time-out work, excludes duplicate evaluation retries, and reports unpriced attempts and unresolved acceptance. Unknown cost is not zero. For historical rows, existing flat estimates are retained as legacy estimates, not normalized prices. Imported regrades use a separate `foundation-regrades/` directory and are not new generation attempts. The optional regrade is a validation of this foundation, not a new architecture result. If needed, associate it with its original generation using `origin_generation_id` and `candidate_digest`.

## Interpretation of the development evidence

The executed notebooks in the base commit report PASS (8/8) for all three architectures on development task 001. MAF hit its function invocation limit despite a passing artifact. Copilot encountered generation and infrastructure timeouts before a successful run; the successful configuration added medium reasoning effort. Hybrid accepted without a revision. Saved notebooks do not contain all prior raw artifacts or billed usage. The history loader reads whatever local artifacts still exist, retains incomplete attempts, and warns that old overwritten evaluation retries cannot be reconstructed. Do not manufacture missing records or classify SDK usage as billed usage.

## Partner-facing questions to test (do not pre-answer)

| Question | Evidence needed in later experiments |
|---|---|
| When is a simple MAF agent sufficient? | Held-out acceptance by task complexity, total latency, cost and failure categories |
| When does native Copilot reduce custom engineering effort? | Compare capability-optimized native tool integrations, implementation/maintenance effort and acceptance; document native tool permissions and sandbox effort |
| When does explicit workflow orchestration improve reliability? | Inject controlled failures at stage boundaries; compare resume/recovery, duplicate work and preserved state |
| When does hybrid justify additional inference? | Stage-level usage and time, revision outcomes, accepted-work delta on harder tasks, cost including failed attempts |
| Which recovers from interrupted migrations? | Kill/timeout experiments with the same candidate and new recovery attempts; distinguish workflow checkpoint from process/session durability |
| Which has the best quality/security/maintainability/economics balance? | Same independent gates, security stress tests, code review, operator burden, actual usage/pricing reconciliation; report tradeoffs rather than a universal winner |

Next: **21 Copilot-native coding agent** in an isolated development environment; **22 MAF-native migration workflow** with middleware/checkpoint/recovery; **23 capability-optimized hybrid**; **24 freeze configurations and compare on 002/004**. No held-out source, grader, or reference is accessed by Notebook 20. The pinned public benchmark is not proof of model-training isolation.
