# Notebook 21 — executable repository migration workloads

**Purpose:** establish a small exploratory benchmark for Notebooks 22 (MAF), 23 (Copilot SDK), 24 (hybrid), and 25 (comparative runner). This is not a representative golden dataset, not Notebook 20 V3, and not a supply-chain auditing system.

## What ships

This additive package was authored against `shivachittamuru/migration-agent-harness` main commit `89de0131cf057d970102134265184e13518c0d2f`. It adds seven files plus this document; no existing tracked file is replaced. It uses `systematic/qualification.py`, `infra/qualification/Dockerfile.seed`, `Dockerfile.executor`, `offline.py`, and the existing Java worker. Keep all old V1/V2 artifacts and results intact. No dependency lock changes.

- `notebooks/21_repository_migration_workloads.ipynb`: concise operational lab.
- `benchmarks/pilots/nb21-cases.json`: two fixed, pinned workloads and a historical calibration pointer.
- `src/migration_agent_harness/systematic/pilot.py`, `pilot_contract.py`: preparation, independent offline checks, resume, manifest, candidate policy and handoff.
- `infra/benchmark-pilot/seed.py`, `Dockerfile.cached`: separate original/reference dependency acquisition and cached-image fast path.
- `tests/test_notebook21_pilot.py`: focused offline regression tests.

## Why these tasks

| Repo | Pinned Git commit | Upstream metadata |
|---|---|---|
| `alt236/jacocoxmlparser` | `627bba5a0150fd7fdb8b58db6d9cc16085fd6526` | 32 Java files, 1,281 LOC, 9 tests, Apache-2.0 |
| `JosePaumard/streams-utils` | `af387cd90f076fef0f873f9900fd9c2a86733610` | 54 Java files, 7,770 LOC, 217 tests, Apache-2.0 |

The exact pinned metadata source is the [300-row dataset revision](https://huggingface.co/datasets/AmazonScience/migration-bench-java-selected/commit/2531a710663631171896a00d8df036ae4509f8b6). The published [JavaMigration experiments](https://github.com/amazon-science/JavaMigration/tree/35b1dce3a5698cde62916ef0312a43f9b0895de9/data/strands_migration_traces/baseline-agent-sonnet-4-5-max-verify) record `min_migration_success=true` and `max_migration_success=true` for both. These are external claims, not local build observations. The spec binds each trace by Git blob SHA. Both pinned source trees were inspected through GitHub: single root POM, no `.mvn` directory, submodule or symlink reported, 43/59 tracked blobs, about 249/338 KB respectively. The original POMs have no parent or custom Maven repository declared; Streams Utils has an inactive-by-default release profile. Actual transitive plugins, dependencies and tests remain untrusted. Each trace's literal editor replacements were checked against the exact pinned source via GitHub; 14 and 12 edits applied uniquely, respectively. The reference solution is an upstream agent result, not a human-maintained target commit. The notebook replays only literal editor operations, never any shell command, and does not download or execute the upstream agent runner.

URI-differ (`mb-java-001`) is historical calibration only; the existing Notebook 19B V2 runner/evidence is reused separately. Do not present it as a new unseen task. The two new tasks are curated using external successful migrations, not selected using any result from our agents.

### Deliberate simplification: source-only migration with a fixed Java 17 POM

The benchmark starting workspace has the source tree's original production code plus the reference's final Maven POM. Every architecture receives that same POM, frozen. For Streams Utils, one test **utility** (`TryAdvanceCheckingSpliterator.java`) receives a predeclared compatibility adjustment before benchmarking, since the published reference requires it. Validate both the unmodified and adapted Java 8 baselines; require the same original test identities and class artifacts. All test files, including the adjusted utility, are immutable during the agent experiment. This changes the benchmark contract compared with the original MigrationBench tasks, so report it as an adapted, source-only pilot. The Java 17 reference must still pass original test-identity and class-artifact checks. No reference production code is included in the agent start workspace. Do not send trace files, private manifests, raw evidence, or reference source to agents. This is a realistic code-migration experiment, not a full dependency-discovery/modernization comparison.

## Run instructions

From the repository root, extract the ZIP with directory structure intact. Do not extract into a separate nested folder unless you then copy its contents to the repo root. In the existing Python 3.12 environment:

```powershell
uv sync --locked
.\.venv\Scripts\Activate.ps1
$env:PYTHONPATH = Join-Path $PWD 'src'
python -m pytest tests/test_notebook21_pilot.py -q
```

Open `notebooks/21_repository_migration_workloads.ipynb`; Run All with defaults (`MODE='inspect'`). No network or Docker actions occur. This reads the Notebook 18 deployment receipt, checks CLI availability and reports the case plan. The initial run uses no task ID editing. Optional `MODE='prepare'` downloads the two pinned Git trees and the two pinned upstream traces; no Maven or Docker execution occurs. This is useful for validating source access, but is not needed before `acquire`.

### Actual build run: choose the appropriate existing approved environment

**If you have a disposable, organization-approved isolated Linux/amd64 Docker host with externally enforced Maven Central-only egress**, configure the notebook:

```python
MODE = 'acquire'
APPROVED_ISOLATED_HOST = True     # only after actual approval
APPROVED_RESTRICTED_EGRESS = True # only after actual boundary approval
ACQUISITION_NETWORK = '<actual approved network>'
APPROVAL_NOTE = '<actual boundary, operator/reviewer and approval context; no credentials>'
```

Leave `ATTEMPT='r1'` and `BASE_IMAGE=''` unless discovery cannot find the trusted Notebook 18 deployment receipt. The script checks for Linux/amd64 Docker and the exact trusted digest, and checks that the named network exists. **That network inspection is not evidence of external egress restriction.** Do not approve if the boundary has not been established. There is intentionally no new Azure provisioning here. If the image is not already available locally, authenticate the trusted host to the discovered existing registry (`az acr login --name <registry>`), then set `ALLOW_PULL=True` or manually pull the printed digest. No credentials are passed into the build containers. A host-side ACR pull requires network access separate from the untrusted build boundary.

Rerun the configuration and batch entry cells, or Run All. Both cases execute serially. A single acquisition container per case builds original Java 8 and private Java 17 source to populate the cache; source snapshots enter via stdin. Only the cache inventory, not the reference source tree, is explicitly copied into a new offline executor image. The existing worker runs `mvn -o package` in fresh containers with `--network none`, non-root user, no host mounts, all capabilities dropped and bounded resources. Maven plugins and source/tests can execute arbitrary code, so these controls and a named network alone are not a hardened malicious-code boundary. A resolved-cache inventory is not provenance, malware attestation, or cryptographic execution proof. Never use corporate credentials or a trusted shared host for arbitrary untrusted execution. Reference and baseline receipts are local and must remain private. The offline build timeout is 240 seconds per Maven execution; the seed is capped at 360 seconds per build and the outer commands have timeouts. Pulls, network acquisition, Docker builds and evidence copying add time. No runtime guarantee is made.

**No restricted egress available?** If the host itself is approved for isolated offline execution, set `MODE='offline'`, `APPROVED_ISOLATED_HOST=True`, and a real `APPROVAL_NOTE`. The thin image derivative reuses the existing URI-differ cache with no networked Maven execution. Missing dependencies are an infrastructure blocker, not a migration failure. The URI-differ cache was populated for a different repo, so this mode may not succeed. If the approved host itself is missing, stop after inspect/prepare; do not work around the boundary. Notebook 21 does not automatically create a VM, firewall, proxy or egress policy. Those actions would require actual subscription-specific approval and validation.

### Resume and stop rule

Both fixed cases are attempted once. `r1-offline` and `r1-acquire` are distinct attempts, so changing modes does not overwrite previous work. READY attempts are replayed/reused even with a new attempt label. Only set `ATTEMPT='r2'` when a real prerequisite was corrected and a failed attempt needs retry. Incomplete execution attempts are preserved; partial preparation is retained in a unique staging folder, not written over. A stale lock must only be removed after verifying no active run. Do not remove a successful local executor image: it is bound to the manifest. No ACR push, Foundry dataset registration, new session pool, or model calls are needed for this milestone.

- `READY`: both new cases passed actual local build controls.
- `PARTIAL`: one new case passed. Start the exploratory benchmark with it plus URI-differ if necessary; report the smaller cohort.
- `BLOCKED`: no new executable case. Read the consolidated reason and raw logs. Do not spend another day on reserve searching or loosen isolation/test checks. The already validated URI-differ calibration remains a separate starting point for the architecture work.

## Handoff

`artifacts/q21/manifests/pilot-<fingerprint>.json` is evaluator-private, create-only, content-addressed. It contains only READY comparison cases and a separate calibration pointer. `pilot-<fingerprint>.jsonl` is agent-visible (task identity, objective, allowed modifications, dataset fingerprint only). Each verified row has hashes of raw build evidence and original/target source snapshots, dependency inventory, local image ID, and policy. The manifest is emitted only after successful checks. A local Docker image ID identifies an immutable local image; it is not an ACR-pullable registry digest. A later explicitly authorized publication step will produce cloud image receipts and verify Azure execution parity. Do not assume this local manifest establishes Azure portability.

For Notebook 22–25, use the same private loader and evaluator for all three architectures. Example (actual paths/IDs obtained from the manifest):

```python
from migration_agent_harness.systematic import pilot
loaded = pilot.load_case(root, result['manifest'], 'nb21-xml-parser')
# Create each agent run in a new isolated directory OUTSIDE the harness repo.
# `isolated_run_dir` must be supplied by the approved workspace allocator.
workspace = pilot.fresh_workspace(loaded, isolated_run_dir)
# Send ONLY loaded['agent_input'] to the model. Apply loaded['readable'] and
# loaded['writable'] at the actual tool boundary. Never pass the full loaded dict.
# Run the appropriate agent architecture here; independent final check:
verdict = pilot.evaluate_candidate(loaded, workspace, evidence_dir)
```

The evaluator enforces original protected-file hashes (including tests/POM), no new/deleted files, expected class paths and Java 17 bytecode, original test identities and clean test results. Separate source-only policy from the older URI-differ-specific POM policy. The existing MAF/Copilot adapters will be integrated in the next notebooks; this package does not implement those adapters. The full loader reads private evidence in the trusted orchestration process; the agent workspace must be externally scoped. Workspace permission callbacks are not a complete OS sandbox. Prevent agent network/search access to upstream solutions during the comparison; public reference availability also means pretraining contamination cannot be ruled out.

## Validation and known limits

Authoring inspection used the actual latest GitHub tree and checked pinned reference edits against pinned source files. Focused regression tests use a mocked worker to test admission, policy, evidence replay, failure handling, isolated execution authorization, immutable artifacts and resume; they do not establish Maven/Java/ACR/Foundry execution. Python syntax and notebook code cells were checked. This environment did not have Docker, Maven, a usable JDK 8, or network access to clone public repositories locally, so **no new repository has been execution-qualified here**. Actual Maven package results, original/adapted Java 8 identity agreement for Streams Utils, target test identities after dependency upgrades, dependency availability, and Azure execution parity remain to be validated on your approved host. Upstream traces used `mvn clean verify`; the existing worker uses offline `package`, so the local checks are explicitly narrower. A Java 17 reference passing is necessary but not sufficient to prove all behavioral equivalence. No private credentials, reference patches or generated evidence are bundled in the ZIP.
