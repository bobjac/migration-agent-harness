# Systematic migration evaluation

## Scope and status

Additive notebook/modules, based on GitHub commit `a2f437a8a5ff2a3f13a2c1bf63f3eb1ab8438558` (19B V2). No SDK/runtime changes, no new migration runs, no resource provisioning, no GitHub writes. Local historical artifacts and the exact Hugging Face snapshot were not available in the staging environment. Real nomination, real historical import and Foundry execution must be validated locally. The existing evaluator's trust boundary is unchanged. The 19B recovery extraction issue is not fixed here; historical review uses bounded in-memory reads, not extraction.

## Install and run

Extract into the existing repository. Use the existing Python 3.12 environment:

```powershell
uv sync --locked
.\.venv\Scripts\Activate.ps1
$env:PYTHONPATH = Join-Path $PWD 'src'
python -m pytest tests/test_systematic_evaluation.py -q
```

The 32 new tests passed in a Linux/Python 3.13 staging environment using previously delivered implementation modules; includes simulated raw-remote evidence replay through the real interpreter and mock Foundry API calls. Not a full V2 regression run or Windows validation. Existing Windows archive tests are still outstanding; don't permanently exclude them from release gates.

Open `notebooks/20_foundry_systematic_evaluation.ipynb`. Run all cells with defaults first. The notebook's default path has no network or Azure calls; missing history and dataset cache are reported. It was executed successfully in staging with 30 code cells and no cached historical artifacts. The source cache in notebook 17 is used read-only. Do not delete historical runs.

## Catalog and qualification

Dataset: `AmazonScience/migration-bench-java-selected`, revision `9ef0d9cefc1382fa5d639452a155b6137f55bbff`, 300 rows; MigrationBench evaluator revision `a022ab3c622deac52f9e8deb4c1111174615301a`. See notebook 16 (test split). The metadata loader first tries the pinned CSV snapshot. If no cache, permit `ALLOW_DATASET_DOWNLOAD=True` (public metadata only). A malformed/missing pinned snapshot must not be replaced with main. Nomination is deterministic and predeclared: single POM, at least five tests, at least one test file, <=200 Java files, <=20k LOC, supported license; two dev and two frozen per LOC band if available. URI-differ is calibration only. All unselected/excluded rows retained. This is a manageable pilot, not representative of all migration projects; LOC is only a proxy for complexity. Frozen means not tuned against, not model-training unseen. Nomination manifest is create-only. If selection changes, use a new label; no replacing failures with easier tasks after seeing agent results.

Enable `RUN_SOURCE_AUDIT=True` for one development nominee and optionally `ALLOW_SOURCE_FETCH=True`. The static audit reads a pinned Git tree and POM, not arbitrary repository code execution. Review hazards, actual license, Maven parent/extension/plugin declarations, repositories, dependency requirements, snapshot-size limits, and test coverage.

**Qualification is deliberately not automated end to end in this notebook.** The existing Java worker image contains URI-differ's dependencies and cannot be assumed to support other workloads. Its authoritative POM policy is also repository-specific. To qualify new tasks without manually solving them:

1. Use the pinned original commit and record file hashes. Review the original POM and build entry points; reject unsupported layouts and risky plugins/extensions or require a separately approved isolation design.
2. Prepare a reviewed task-specific policy protecting original tests, dependencies, build settings and source paths. Approve only relevant migration changes. A generic mutable POM is not an acceptable substitute. Pin the policy and source manifest.
3. Acquire original dependencies and a reviewed bounded target dependency catalog in a disposable, credential-free, isolated acquisition environment with approved egress/repository controls. Pin resolved artifacts/checksums, build a reviewed toolchain/cache image, and use the same image digest for every arm. Do not run Maven on the trusted host or give candidate code cloud credentials. Cache miss during candidate execution is an infrastructure ERROR; investigate offline and create a new environment version if required. Do not infer target dependencies from a reference solution.
4. Run the original Java 8 baseline and record exact test identity multiset, required class paths, source integrity and class headers. Run an unmodified Java 17 probe. If it is already target-compatible, exclude it from this migration-required cohort. A failure solely due to unavailable dependencies is not a qualified migration problem. Pin test/runtime metadata and record qualification exclusions. No need to manually construct a complete migrated solution for each repo.
5. Exercise negative controls: modified test rejection, wrong bytecode rejection; validate evaluator parser with reviewed fixtures and the known positive-control workload. If the target probe cannot establish a meaningful migration requirement, keep pending. Extend behavioral checks separately, before freezing. A new task is not qualified merely because the metadata says it builds.
6. Persist reviewed evidence under `artifacts/systematic-evaluation/cohort-v1/qualification/<task-id>/`: `source.json`, `policy.json`, `dependency_catalog.json`, `baseline_evidence.json`, `negative_control_evidence.json`, `target_probe_evidence.json`. Receipt hashes bind the actual bytes of these documents. Record external raw evidence paths/hashes within those documents. `receipt.json` fields are in `systematic/core.py::qualification`, with explicit source/target results, target failure category, controls, image digest, reviewer and corresponding SHA256 values. The admission reader checks the documents' hashes but relies on a trusted reviewer for their factual content. Do not create a fictitious positive receipt. A new admission manifest version is needed after qualifications change. The new runner and acquisition automation are deferred, not claimed complete.

Official MigrationBench has Docker and local modes. The official Docker option is useful for separate external benchmark validation, but does not automatically satisfy our stricter isolation and policy constraints. Never use the local mode for arbitrary unreviewed source on your trusted laptop. Our acceptance score remains local and is not an official MigrationBench score.

## Historical evidence and qualitative calibration

Expected inputs: notebook 17 `repo-native-v2-209e9c2fb83a` config/attempt/patch; notebook 18 `az-b546707ef31c` config/control rows and raw `remote.json`; notebook 19 `copilot-remote-v6-opus55`; notebook 19B `19b-recovery-gpt52-v1`, `19b-recovery-gpt52-v2`, `19b-fresh-opus55-v2`. Missing or mismatched evidence is not a PASS. The v2 label containing recovery is classified from persisted mode/parent. Original NB17 ERROR is unchanged and separate from NB18 saved-candidate reevaluation. Import currently covers this explicit cohort, not every historical attempt or invoice; no claim of comprehensive economics. New run records remain untouched. Replay uses the stored raw data, existing evaluator and temporary directories, no Azure calls. It is not independent verification against malicious evidence. Candidate A uses the saved patch plus historical receipt, B/C use candidate ZIP diff against pinned source; no candidate execution. Inspect all files and verify actual results locally. Review rows are calibration, not frozen test data.

Human reviewer: copy `human-ratings-template.json` to `human-ratings.json`, score 1–5 for each criterion and cite changed code; use consistent reviewer identifiers. Compare human/LLM agreement only for real paired labels. Three accepted examples are useful for initial calibration but inadequate to prove judge reliability. Add independent human-reviewed failure controls and more diverse workloads later. A supplemental score never overrides the deterministic gate. No cost estimates inferred from reported cache tokens.

## Foundry (optional)

Current docs specify `azure-ai-projects>=2.8.0` for custom prompt/code evaluators. Inspect `uv pip show azure-ai-projects openai` and current lock. Do not blindly upgrade MAF/Copilot dependencies. If the installed SDK lacks the documented interfaces or version, use a separate Python 3.12 kernel, e.g.:

```powershell
uv venv .venv-eval --python 3.12
uv pip install --python .venv-eval\Scripts\python.exe 'azure-ai-projects>=2.8.0' azure-identity python-dotenv truststore huggingface-hub ipykernel
.\.venv-eval\Scripts\python.exe -m ipykernel install --user --name migration-eval --display-name 'Migration evaluation (Python 3.12)'
```

Use your approved package index (the above uses configured uv defaults; corporate policy may require explicit approved index). Local historical replay uses the existing Python modules and standard library; no agent-framework imports on the new module path. Select this kernel only for notebook 20 if necessary. Record actual versions with experiment metadata. No changes to main pyproject or uv.lock are included.

Use existing `.env` with `FOUNDRY_PROJECT_ENDPOINT`, signed-in Azure CLI and an explicit supported judge deployment. Confirm Foundry role/permissions, region and policy permit dataset upload and preview evaluator creation. Set `JUDGE_DEPLOYMENT` in the notebook. Inspect `review.jsonl` in full and ensure no credentials, internal code or confidential information; set `APPROVED_REVIEW_SHA256` to its printed hash only after review. All three calibration records required by the notebook. `RUN_FOUNDRY=True` uploads the versioned asset, registers content-named evaluator definitions and submits a dataset evaluation using precomputed diffs. Three model-judge criteria by default; all six can be selected explicitly (changes require a new label). It incurs judge costs. Code evaluator mirrors existing deterministic acceptance (no Maven in sandbox; its service schema still needs deployment_name). The upload API may use project-managed storage; do not assume it bypasses or complies with private networking. If blocked, stop, keep local artifacts, and revisit in notebook 21; don't change organizational security controls.

The module records a create-only intent, dataset ID, evaluator names/versions, eval ID, run ID and returned results. There is no silent retry of cloud create operations. Reconcile partial creations in the portal before retrying. SDK previews and deployment support require actual validation. Content-derived names are not service-enforced immutable versions; don't edit them in place. After submission, switch `RUN_FOUNDRY=False`, `READ_FOUNDRY_RESULTS=True`; the read makes one status check, retrieves result pages if terminal, and joins completed results by candidate identity/diff hash. Inspect Evaluation in the portal; compare criteria and reasons, not the aggregate judge pass flag. If the service returns a changed output schema, preserve raw output and stop rather than guessing row order. Foundry trace IDs are retained locally with attempt lineage, not automatically connected to specialized agent evaluation UI.

## References (official, inspected Dec 13 2026)

- [MigrationBench](https://github.com/amazon-science/MigrationBench)
- [Selected dataset](https://huggingface.co/datasets/AmazonScience/migration-bench-java-selected)
- [Dataset evaluation API](https://learn.microsoft.com/en-us/azure/foundry/observability/how-to/cloud-evaluation-datasets)
- [Other custom evaluators (preview)](https://learn.microsoft.com/en-us/azure/foundry/concepts/evaluation-evaluators/other-custom-evaluators)
- [Quality rubric evaluators](https://learn.microsoft.com/en-us/azure/foundry/concepts/evaluation-evaluators/quality-rubric-evaluators)
- [Retrieve evaluation results](https://learn.microsoft.com/en-us/azure/foundry/observability/how-to/cloud-evaluation-results)

No Dynamic Sessions recreation needed. Delete the old pool if still present, after verifying identity (use prior notebook's cleanup procedure); retain the verified image and environment. Keep private Blob publication deferred.
