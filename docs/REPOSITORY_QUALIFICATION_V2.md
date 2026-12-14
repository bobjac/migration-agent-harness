# Notebook 20 V2 — Repository qualification setup

Preserve `notebooks/20_foundry_systematic_evaluation.ipynb` and its artifacts. V2 is an additive notebook, not a replacement. It was developed against commit `66846f0b451068c7cc24389f7c8f6c4e084f7556` (V1 systematic evaluation). No dependency pins or existing source files are changed.

## Goal and scope

Qualify the original stratified nominees, plus optional deterministic reserves, using actual isolated builds and evidence. The default minimum is two repositories per complexity-band/split combination (12 total). URI-differ remains calibration, not unseen evaluation. The local golden manifest contains the evaluator contract; Foundry receives the agent-visible task projection with the manifest fingerprint, not reference patches, raw logs or test identities.

The new code runs the existing `infra/remote-execution/worker.py` in local Linux/amd64 Docker containers. It does not provision or call Azure Dynamic Sessions. An ACR digest is required before admission; Azure deployment/runtime parity remains to be tested in notebook 21. No agent or judge requests occur here. Actual qualification and cloud registration have not been executed in the staging environment.

## Prerequisites

- Repository Python 3.12 and its locked environment; Jupyter, Git, Docker Linux containers (amd64), existing ACR, existing Foundry project.
- `artifacts/systematic-evaluation/cohort-v1/nomination-manifest.json` produced by V1. If absent, rerun only V1 metadata/nomination cells (no judge calls).
- The trusted existing dual-JDK execution image, pulled by its exact registry digest. The V2 Dockerfiles clear the active old `/opt/m2` directory and seed a task-specific cache; inherited lower layers are not erased. Do not use an arbitrary public image as the base.
- Organization-approved disposable execution VM or equivalent isolation, with an independently enforced egress allowlist restricted to Maven Central for dependency acquisition. A Docker network's name is **not** an egress control. No host mounts, credentials, Docker socket, privileged mode or broadly connected untrusted builds. Review parent POMs, build plugins, source/test code, dependencies and licenses before running. The fixed mirror is `https://repo.maven.apache.org/maven2`; if your corporate environment requires another approved proxy, adapt and review this acquisition design rather than bypass controls. Maven build/plugin execution is not fully trusted, even after review. Resource limits reduce risk but do not create a hostile-code security boundary.
- The dependency preparation phase runs reviewed Maven package builds, including tests, online inside the restricted container. This is deliberately separate from offline qualification. It may fail to acquire dependencies for some target configurations. It is not an SBOM, vulnerability scan or artifact-provenance attestation. Original dynamic dependencies are frozen only insofar as the resolved artifact bytes and offline image are pinned; review any such dependency explicitly. Do not allow mutable versions in new dependency alternatives.

PowerShell from the repository root:

```powershell
uv sync --locked
.\.venv\Scripts\Activate.ps1
$env:PYTHONPATH = Join-Path $PWD 'src'
python -m pytest tests/test_repository_qualification.py tests/test_systematic_evaluation.py -q
```

65 tests passed in the staging environment (33 new and 32 V1 tests), using Python 3.13.5 on Linux and copies of the exact committed dependencies. The new tests simulate raw worker and Foundry responses; they do not run Docker, Azure or a model. Run on Windows/Python 3.12 locally. The previously deferred Windows recovery archive bug is not fixed here; this path exports Git blobs instead of restoring old recovery ZIPs. The existing worker's evidence parsing is reused, not independently security hardened.

## Run sequence

Open `notebooks/20_v2_repository_qualification.ipynb`. The implementation is visible in cells and duplicated in `systematic/qualification.py`; Docker scripts are visible in the notebook and shipped as files. All live flags default false. Run all cells once; then turn on only the relevant flag and rerun configuration plus downstream cells. Turn it off after use. Do not run all live flags at once.

### 1. Nomination and preparation

Run the default notebook, inspect the nominated tasks and select one small pilot ID in `SELECTED_TASKS`. Set `PREPARE_TASKS=True`; set `ALLOW_SOURCE_FETCH=True` only for an explicitly permitted fetch of the pinned public source. V1 is read-only. New artifacts use `artifacts/q20/` to shorten Windows paths. Source inspection rejects non-single-module or hazardous layouts, oversized files, unsafe paths, Maven extension config and unsupported POMs. A source inspection failure can exclude a candidate or leave it pending. New attempts use new labels.

Review `artifacts/q20/p/<task>/<prep>/source.json`, `source/`, `policy.json`, and `pom-variant-*.xml`. The default target variant changes compiler version to 3.11.0 and configuration to release 17, retaining unrelated settings. The original POM is also allowed so Java edits need not always use the mechanical variant. Before preparing a new label, optional explicit alternatives may include Surefire 3.2.5 (`ALLOW_SUREFIRE_UPGRADE`) and up to three complete sets of existing literal dependency version changes (`DEPENDENCY_ALTERNATIVES`). No arbitrary changes to parent, exclusions, tests, plugin configs or new dependencies. Unsupported repository requirements remain pending or excluded; design a new reviewed policy rather than weakening this one. Do not use reference solutions to choose alternatives.

After actually reviewing the three approval fields in `review-template.json`, copy it to `review.json` and complete it, or use the `PREPARATION_REVIEWS` map and `SAVE_PREPARATION_REVIEWS=True`. The approval binds source/policy hashes.

### 2. Qualification (pilot first)

Use a trusted shell and authenticate to the existing ACR; obtain `BASE_IMAGE` from the earlier deployment receipt's `image` field. Example commands (replace placeholders; do not run without authorization):

```powershell
az acr login --name <registry-name>
docker pull --platform linux/amd64 <registry>/<image>@sha256:<digest>
docker info --format '{{.OSType}}/{{.Architecture}}'
```

The implementation requires a named Docker acquisition network and an operator-approved, externally enforced Maven Central-only network boundary. Do not use the default bridge/host network or assume creating a new bridge is sufficient. If no compliant execution environment is available, this is a real blocker: leave the live flag false. Run the notebook in an approved environment or ask the infrastructure/security team for one. The notebook does not change network policy or create an Azure VM.

Set `BASE_IMAGE`, `ACQUISITION_NETWORK`, `ACQUISITION_APPROVAL='APPROVED_ISOLATED_MAVEN_CENTRAL_ONLY'` after establishing the boundary, then `RUN_QUALIFICATION=True`.

For each selected reviewed task, actual execution is:

1. Build the preparation container using the pinned base. Remove active old cache.
2. Acquire the original Maven dependencies with Java 8 and then acquire dependencies for each mechanical Java 17 variant. No Java migration source is authored.
3. Copy only the Maven cache via bounded, path-validated tar; record content hashes. Build final offline image; independently verify inventory inside it.
4. Run unmodified Java 8 baseline in fresh no-network container, require nonempty tests, zero errors/failures/skips and major version 52.
5. Run original source on Java 17. Already passing with major 61 is excluded. Missing dependencies, build timeout and unclassified/infrastructure errors do not establish migration need.
6. Run each approved POM variant on Java 17 in fresh no-network containers. Any infrastructure ERROR leaves the task pending. Test identity and class paths must match original baseline for a target PASS.
7. Mutate protected test/POM in a temporary copy and verify policy rejection. Replay observed Java 8 build evidence against major 61 to check wrong-bytecode rejection; remove test/class evidence in negative-control copies to check gates. These are not new successful Java 17 executions. Positive Java 17 target proof exists only when an actual variant PASS is observed.

Inspect `execution-summary.json`, `acquisition.json`, `dependency_catalog.json`, raw build folders and Maven logs. Confirm the target failure is genuinely related to the migration, not unrelated; review that the task is feasible under the policy. A compiler-only or approved POM variant PASS gives actual Java 17 solution evidence. Other tasks may qualify as executable and meaningfully challenging with reviewed feasibility, but their solution is not demonstrated. Record this distinction; if feasibility cannot be established, do not approve. Complete `qualification-review.json` or use `QUALIFICATION_REVIEWS` and `SAVE_QUALIFICATION_REVIEWS=True` after reading evidence. The code replays raw evidence and checks hashes, not only review flags.

If a task fails due to environment, preserve the run, set a new `RUN_OVERRIDES[task_id]`, and retry only that task. For policy/source changes use new `PREP_OVERRIDES` and `RUN_OVERRIDES`. Interrupted writes must be reconciled. Source and cache size limits may exclude larger candidates; do not remove bounds just to admit them. The pipeline is deliberately conservative. Windows path length, Docker stdin/copy/build behavior and real Maven dependency resolution still require live validation.

### 3. Publish tested image

After the qualification review succeeds, authenticate Docker to the actual ACR, set `ACR_REGISTRY='<registry>.azurecr.io'`, `APPROVE_ACR_PUSH=True`, `PUBLISH_IMAGES=True`. Each image is tagged with task and image ID, pushed, then pulled by immutable digest; the local image ID must match. ACR write intents/receipts prevent blindly replaying ambiguous writes. Registry storage charges may apply. Preserve the digest and verify appropriate future ACA pull permissions. No session pool is created.

### 4. Complete representative cohort

Repeat steps 1–3 for the other nominees. `SELECTED_TASKS='all'` is explicit and should be used only after the pilot and review prerequisites. Each task requires its own review. The admission table covers every nominee; no model scores affect selection. To fill missing strata, set `RESERVES_PER_BAND=2` or `4` before evaluating models. This expands V1 deterministically and keeps prior assignments; no V1 mutation. Default minimum 2 qualified repositories per each of 3 complexity bands × 2 splits (12). Explicit `MIN_PER_STRATUM=1` permits a smaller 6-task pilot with all strata; record rationale, never call it a 12-task cohort. A lack of qualified coverage is a blocker, not a reason to write an incomplete golden file.

### 5. Freeze and register

Set `FREEZE_GOLDEN=True`, `FREEZE_APPROVAL=True` only after coverage passes. `freeze_golden` replays all admission rows, binds evidence hashes and writes the local manifest create-only at `benchmarks/golden/mb-java-repository-v1.json`. It generates `artifacts/q20/mb-java-repository-v1.jsonl` containing only task inputs plus split and manifest fingerprint. The evaluator-only contract stays local.

Review the exact JSONL. In the main pinned environment inspect `uv pip show azure-ai-projects`; use the existing compatible project SDK rather than changing the main lock file. The documented `AIProjectClient.datasets.upload_file(name=..., version=..., file_path=...)` and `.get(name=..., version=...)` operations are used. Ensure `.env` has actual `FOUNDRY_PROJECT_ENDPOINT` and `az login` is working. Set `APPROVED_GOLDEN_JSONL_SHA256` to the printed digest, then `REGISTER_GOLDEN=True`. This registers name `mb-java-repository-v1`, version `1`, and reads the dataset ID back. It does not run evaluations or check cloud content download. Existing version collisions and partial writes require manual reconciliation; do not overwrite. Project-associated Blob upload may be blocked by organizational networking policy; do not bypass, leave registration pending until approved access is available.

## Required artifacts at completion

| Location | Contents |
|---|---|
| `artifacts/q20/plan-<hash>.json` | Nomination lineage and any deterministic reserve expansion |
| `artifacts/q20/p/<task>/<prep>/` | Pinned source tree, source and policy JSON, POM variants, review receipt |
| `artifacts/q20/r/<task>/<run>/` | Acquisition receipt, dependency inventory, local image ID, baseline/target/variant snapshots and raw reports, verdicts, controls, execution summary, qualification review, ACR image digest receipt |
| `artifacts/q20/admission-<hash>.json` | All nominated task statuses, evidence and exclusion reasons |
| `benchmarks/golden/mb-java-repository-v1.json` | Authoritative immutable qualified cohort, splits, evidence hashes, per-task pinned image and private evaluation contract |
| `artifacts/q20/mb-java-repository-v1.jsonl` | Agent-visible Foundry projection, no private evidence |
| `artifacts/q20/foundry/golden-v1/receipt.json` | Foundry dataset ID, version, row count, approved JSONL SHA256 and local manifest fingerprint |

All four completion flags must be true. Keep the actual raw artifacts available for reproducibility; the receipt is not proof against malicious code or a cryptographically signed build attestation. Do not commit sensitive logs or account-specific private files into the public repository. Preserve V1 and prior historical experiments.

## Handoff and cleanup

`load_qualified_task()` returns agent input, source directory, pinned image, readable/writable paths, baseline and task-specific policy callable. The existing Copilot `controlled/live.py` is still URI-differ-specific. Before generalized model execution, parameterize its prompt and diagnostics to use this contract and avoid putting evaluator-only data into agent context. Notebook 21 can orchestrate these tasks, validate Azure worker parity, and publish evidence through approved private Blob connectivity. Do not give untrusted sessions storage credentials.

The notebook creates local images and ACR image versions, not a Dynamic Sessions pool. After image verification and evidence capture, remove disposable local images individually if appropriate (no blanket Docker prune). Delete any leftover session pool from previous experiments using the previously reviewed cleanup commands; do not delete retained infrastructure. Private storage publication, cache pricing semantics, actual Azure run qualification and hardened evidence collection remain separate tasks.

Suggested commit message: `feat: qualify repository migration workloads and freeze golden evaluation dataset`
