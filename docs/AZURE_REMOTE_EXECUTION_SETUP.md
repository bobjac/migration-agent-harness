# Azure remote Java/Maven execution

Notebook 18 is a first Azure execution slice, not the final production harness. It independently evaluates four repository snapshots with **zero LLM calls**. It uses the exact notebook 17 policy/acceptance functions, a cloud-built Maven cache and a new Azure custom container session for each candidate.

## 1. What is new

Extract the entire ZIP into the existing `migration-agent-harness` repository root. It adds only:

```
notebooks/18_azure_remote_execution.ipynb
src/migration_agent_harness/evaluation/azure_sessions.py
infra/remote-execution/base.bicep
infra/remote-execution/pool.bicep
infra/remote-execution/Dockerfile
infra/remote-execution/worker.py
infra/remote-execution/provision.ps1
tests/test_remote_execution.py
docs/AZURE_REMOTE_EXECUTION_SETUP.md
```

No modifications to notebook 17, dependency lock, previous adapters or prior results. Existing `.venv`, `azure-identity`, `truststore`, Git and pytest are sufficient; no new Python package installation is intended. No local Docker, Java, Maven or Copilot startup is needed.

## 2. Before running

From PowerShell at the repository root:

```powershell
.\.venv\Scripts\Activate.ps1
$env:PYTHONPATH = Join-Path $PWD 'src'
python --version
python -m pytest tests/test_benchmark_foundation.py tests/test_remote_execution.py -q
az version
az bicep version
```

If Bicep is not installed, `az bicep install`. Update Azure CLI if the documented commands/API versions are unsupported. Do not change the existing SDK pins for this lab. The new test suite passed 17 offline tests in the authoring environment; your existing 12 tests were not rerun there. The test suite exercises a local HTTP server with a mocked Maven operation, not Azure.

Check the saved evidence:

```powershell
$old = 'artifacts/repository-migration/mb-java-001/runs/repo-native-v2-209e9c2fb83a'
$evidence = Join-Path $old 'evidence/72a9354cd8de4559a995cedb19477d1f'
Get-FileHash (Join-Path $evidence 'candidate.patch') -Algorithm SHA256
Test-Path (Join-Path $evidence 'attempt.json')
Test-Path (Join-Path $old 'config.json')
git cat-file -t 8e1219c8f0470ef3a8876564254529e5291d2ff3
```

The last command should return `blob`. If not, fetch the Git history (`git fetch origin main`; if the checkout is shallow, fetch sufficient history). The notebook pins the exact committed 72-cell notebook 17 Git blob inspected during implementation, verifies its SHA-1 object identity, and uses only reviewed deterministic cells. It does not execute notebook 17 as a whole. If the pinned blob is still unavailable, stop and recover that revision rather than substitute a different evaluator. This transitional mechanism keeps the first remote test's acceptance contract unchanged; later extract those functions into regular modules.

Open notebook 18 with the consolidated `.venv` kernel. Run local preparation through the cell printing the ACR build context. This reconstructs baseline, positive control, negative control and the saved Copilot patch. It checks the original source hash, historical config/attempt, patch SHA256, changed file set and test integrity. No remote uploads occur at this stage. The normalized disposable patch does not capture any original candidate line-ending-only differences; the raw saved patch is retained and hashed.

## 3. Choose Azure subscription and cost boundary

Azure Container Apps custom container sessions use Hyper-V isolated session containers. Custom session pools are billed on dedicated E16 compute nodes, not merely on individual Maven build durations. A warm pool may cost money even when idle. This lab creates **one** session pool (one ready session, one concurrent session) with two JDKs. Keep it only as long as needed. Basic ACR and other retained resources may also incur charges. No price is assumed for your subscription. Check the Azure pricing calculator and Azure Cost Management budget; a budget alert is not a hard spending cap.

Use an approved Azure subscription with permission to create an isolated resource group, deploy ACR/ACA/managed identity, run ACR Tasks, read the registry artifact digest and assign scoped RBAC roles. Owner or appropriate combinations of Contributor plus role-assignment permissions may be needed. Corporate Azure Policy may require particular regions, network controls or tags; review rather than bypass. The default region is `westus2`, listed as supported in current Microsoft documentation; live capacity/quota and policy are subscription-specific. Verify the region in portal. Do not assume existing Foundry resource groups are suitable or reuse their credentials.

```powershell
az login
az account list --output table
az account set --subscription '<subscription-guid>'
az account show --query '{name:name,id:id,tenant:tenantId}' -o table
az provider show --namespace Microsoft.App --query "resourceTypes[?resourceType=='sessionPools'].{locations:locations,apiVersions:apiVersions}" -o json
az bicep build --file infra/remote-execution/base.bicep --stdout | Out-Null
az bicep build --file infra/remote-execution/pool.bicep --stdout | Out-Null
```

Bicep compilation is deliberately a local preflight, because Bicep/Azure CLI were unavailable in the authoring environment.

## 4. Provision and build the image in Azure

From the notebook's printed context path, use the exact directory `context-<16 hex chars>` (not a repository root). Example:

```powershell
.\infra\remote-execution\provision.ps1 `
    -SubscriptionId '<subscription-guid>' `
    -Context 'artifacts/azure-remote/mb-java-001/context-<fingerprint>' `
    -Location westus2
```

Optionally supply `-ExecutorObjectId '<your Entra user object ID>'` if Microsoft Graph lookup is restricted. The script is written for an interactive signed-in **user**, not an unattended service principal. The dedicated resource group is `rg-migration-harness-remote-lab` by default; you may specify `-ResourceGroup` to a new lab group. It refuses an existing group lacking the lab purpose tag or a different region. It sets the selected Azure CLI subscription explicitly.

The provisioning stages are:

1. Register required resource providers; create or validate the tagged dedicated group.
2. Deploy `base.bicep`: Basic ACR (admin disabled, legacy registry RBAC for this dedicated one-repository lab), managed pull identity with AcrPull, workload-profiles ACA environment. No Application Insights or Log Analytics integration yet.
3. Verify trusted build context file count and SHA256. Use `az acr build` to build in Azure (AMD64) and push. Trusted original and positive control Maven builds populate `/opt/m2`; the final multi-stage image contains only cache, JDK 8, JDK 17/Maven and worker, not the source/control layers. The base image tags are version-specific but mutable; the final output image digest is pinned. ACR quick build requires access to public Docker Hub, Maven Central and OS package repositories under your organization's policy.
4. Deploy `pool.bicep` using the immutable digest. The session pool has `EgressDisabled`, 2 CPU/4 GiB per session, timed 600-second cooldown, one concurrent and one ready session. The pull identity is explicitly `lifecycle: None` inside the session. No identity or secrets are intentionally injected into candidate execution.
5. Assign `Azure ContainerApps Session Executor` at pool scope and verify live configuration. Write `artifacts/azure-remote/mb-java-001/deployment.json` locally.

The script uses direct Azure CLI + Bicep rather than azd for this two-stage build/provisioning experiment. The later deployment milestone can wrap these resources in an azd project. It does not alter your existing Foundry project or other resource groups.

If the script fails after a pool is created, **delete the pool or group** rather than leaving it running. Inspect deployment operations in Azure portal or `az deployment operation group list` for the named base/pool deployment. RBAC propagation may take time. If an ACR pull is denied, check registry role-assignment mode and the pull identity's role; never enable admin credentials as a shortcut. If organization policy requires ABAC, adapt the lab templates deliberately using the approved repository-scoped role and ACR Tasks authorization; do not change a shared registry. ACR build errors from Maven or package acquisition are infrastructure failures; inspect the run log rather than modifying candidate source or allowing network in sessions.

## 5. Execute the four evaluations

Resume the notebook at deployment verification. It queries the actual ARM session pool and checks endpoint, image digest, egress and identity lifecycle. Then it uses `AzureCliCredential(process_timeout=30)` and the data-plane audience `https://dynamicsessions.io/.default`. The worker protocol is JSON over HTTPS through the pool management endpoint. `POST /build?identifier=...` submits a deterministic bounded archive; `GET /result?identifier=...` polls; `POST /.management/stopSession?api-version=2025-02-02-preview&identifier=...` requests cleanup. A fresh opaque identifier is generated per build. No POST retry is performed after an ambiguous network failure.

Set `RUN_REMOTE=True` at the explicit gate. Run sequentially:

| Snapshot | JDK used | Expected |
|---|---:|---|
| Baseline | 8 | PASS; 83 original tests; bytecode 52 |
| Human positive | 17 | PASS; same original tests/classes; bytecode 61 |
| Wrong bytecode | 17 | FAIL, `wrong_bytecode_version`; same tests; bytecode 52 |
| Saved Copilot patch | 17 | Independently determined PASS/FAIL/ERROR |

Only the first three controls are mandatory gates. The fourth candidate's outcome is recorded without forcing PASS. No original attempt records are rewritten. The session receives only the candidate archive and expected hashes, no LLM credentials, no host mounts or Docker socket. Each session executes a fixed Maven offline package command with a 240-second build timeout and 600-second nominal client poll deadline; network request/cleanup time can extend total wall time. The session-pool isolation protects the orchestrator from candidate code, but the educational worker and build share the same sandbox/user; malicious code can interfere with local evidence or availability. Do not send unreviewed partner or adversarial code in this version.

Local records live at `artifacts/azure-remote/mb-java-001/runs/az-<configuration hash>/`. This includes config, separate per-candidate records, raw returned JSON, logs, Surefire XML and class headers, and the summary. Class headers are not full `.class` files. Azure storage and traces are deferred. Original local candidate evidence remains under the original run; do not delete or overwrite it.

## 6. Troubleshooting and resuming

| Observation | Meaning / next step |
|---|---|
| `azure_authentication` / 401 | Verify CLI sign-in, subscription/tenant and Entra audience. Do not print token. |
| `azure_authorization` / 403 | Verify pool-scoped Session Executor role and propagation. |
| HTTP 429/502/503/504 | Pool capacity, startup or platform issues; check pool provisioning and node count. The client retries safe health/poll requests only. |
| `remote_poll_timeout` | Check worker startup, build logs if available, and pool capacity. No automatic resubmission. |
| `offline_dependency_unavailable` | Cache lacks dependency. Review approved cache build, rebuild an image from trusted sources, and create a new run fingerprint. |
| `maven_build_or_test_failure` | A functional failure with a recognized compiler/test diagnostic. Inspect the preserved log. |
| `invalid_build_evidence` | Malformed, missing or oversized evidence. Do not promote to PASS. |
| `session_stop=unconfirmed` | Inspect pool; wait for timed cleanup or delete the pool before further work if necessary. Do not treat stop request as proof of deletion. |
| Patch apply or source hash mismatch | Stop. Recover the exact pinned source or original patch. Do not regenerate Copilot. |

A rerun of the same experiment configuration reuses recorded PASS/FAIL/ERROR. Set `RETRY_ERRORS=True` only after correcting the cause; previous diagnostic records are archived. A new image digest or changed evaluator code creates a new run; no need to regenerate the Copilot candidate. Do not rerun all prior models. Keep `.env`, deployment record, logs, patch and artifacts out of public commits. The notebook contains local path outputs, so review/clear outputs before pushing if needed.

## 7. Cleanup — do not leave a dedicated pool idle

The client attempts to stop each session; this does not remove the pool. Delete the pool after the four evaluations, or immediately if the experiment is blocked. Use the exact ID from `deployment.json` or the Azure portal:

```powershell
$deployment = Get-Content 'artifacts/azure-remote/mb-java-001/deployment.json' -Raw | ConvertFrom-Json
az account set --subscription $deployment.subscription
az resource show --ids $deployment.pool_id --api-version 2026-01-01 --query '{name:name,location:location,nodeCount:properties.nodeCount}'
# After reviewing the pool identity, delete only this lab pool:
az resource delete --ids $deployment.pool_id --api-version 2026-01-01
```

If `deployment.json` wasn't written after a partial deployment, find `mb18-java` in the dedicated group through the portal or `az resource list --resource-group rg-migration-harness-remote-lab`. Review the scope first. You can retain ACR and environment for milestone 19; these can still incur charges. Or delete the entire dedicated group after confirming the resource list and `purpose=mb18-remote-lab` tag, never a shared Foundry group:

```powershell
az group show --name $deployment.resource_group --query tags
az resource list --resource-group $deployment.resource_group --output table
# Explicit destructive action only if the group is exclusively this lab:
az group delete --name $deployment.resource_group
```

## 8. Verification status and references

Verified: 30 notebook code cells compile; notebook structure validated; 17 offline tests pass; reviewed GitHub notebook 17 blob and persistence implementation (short atomic-write filename). The GitHub configuration module returned `AzureCliCredential()` in the inspected revision despite the reported prior timeout fix; this notebook explicitly uses the 30-second timeout without modifying existing SDK code. Not verified: real Bicep deployment, ACR build, JDK copy/runtime combination, session routing or capacity in your Azure subscription, actual control outcomes, or candidate acceptance. The current evaluator is local MigrationBench-inspired scoring, not the complete official benchmark; tests are visible and API/method preservation is incomplete. No claim of production readiness or full cost measurement.

Official references consulted:
- https://learn.microsoft.com/azure/container-apps/sessions
- https://learn.microsoft.com/azure/container-apps/sessions-custom-container
- https://learn.microsoft.com/azure/container-apps/sessions-usage
- https://learn.microsoft.com/azure/container-apps/session-pool
- https://learn.microsoft.com/azure/container-apps/billing
- https://learn.microsoft.com/azure/container-apps/quotas
- https://learn.microsoft.com/azure/templates/microsoft.app/sessionpools
- https://learn.microsoft.com/en-us/rest/api/resource-manager/containerapps/container-apps-session-pools/create-or-update?view=rest-resource-manager-containerapps-2026-01-01
- https://learn.microsoft.com/azure/container-registry/container-registry-quickstart-task-cli
- https://learn.microsoft.com/azure/container-registry/container-registry-rbac-abac-repository-permissions
