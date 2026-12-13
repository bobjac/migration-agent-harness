# Azure observability and durable evidence lab

## Goal and scope

Notebook 19 reuses the completed notebook 17/18 records to validate content-free tracing and a create-only, verified evidence upload. A separate optional bridge uses the saved candidate with the new Azure-backed build checker. A fresh native Copilot run is strictly opt-in. No new agent run or remote build is required for historical replay. Keep the session pool deleted until the optional bridge. Do not rerun notebooks 17 or 18.

The bundle adds a notebook, small modules, tests, a storage Bicep template and a pool-only recreation script. It also replaces exactly `src/migration_agent_harness/evaluation/azure_sessions.py` with a narrowly scoped stop-response fix against the inspected Git blob `0a862fd43755c978ea48febe0ba3ca2c7b7a13fd`. Review this diff before committing. Azure documents HTTP 200 `text/plain` for `stopSession`; the previous code attempted JSON decoding. This explains a possible false `unconfirmed` result, but historical errors must be inspected before attributing them to the parser. `requested` means successful HTTP acknowledgement, not independent proof of destruction. No historical result is changed.

## 1. Dependencies and local validation (PowerShell)

Extract into the repository root. Keep the existing consolidated Python 3.12 `.venv` and native runtime 1.0.118. Run:

```powershell
.\.venv\Scripts\Activate.ps1
$env:PYTHONPATH = Join-Path $PWD 'src'
uv add azure-storage-blob opentelemetry-sdk azure-monitor-opentelemetry-exporter --prerelease allow
uv lock
python -m pytest tests/test_benchmark_foundation.py tests/test_remote_execution.py tests/test_observability.py -q
```

The standalone exporter may be prerelease; review the resolver's changes (`git diff -- pyproject.toml uv.lock`) and keep the pinned MAF/Copilot versions unchanged. Do not use an unapproved package index or disable TLS. If already installed, verify with `uv pip show azure-storage-blob opentelemetry-sdk azure-monitor-opentelemetry-exporter` and record exact versions in the lock. Restart notebook kernel after adding dependencies. Run the notebook from its first cell; it checks the existing saved evidence in `artifacts/`. If those paths are missing, restore the original evidence rather than regenerating an agent. The optional remote section requires the pinned notebook 17 Git blob to be available (`git cat-file -t 8e1219c8f0470ef3a8876564254529e5291d2ff3`), so keep repository history.

## 2. Application Insights / Foundry

Reuse the Application Insights resource connected to your Foundry project. In Foundry project settings or Tracing, inspect the connected Application Insights resource. If none is connected, connect an approved existing resource or create one through the portal following the current [Foundry tracing setup](https://learn.microsoft.com/en-us/azure/foundry/observability/how-to/trace-agent-setup). Avoid creating duplicate telemetry resources. In the Application Insights resource Overview, obtain its connection string. Store it only in your ignored local `.env` or a process environment variable, never in a notebook cell or committed file. This lab uses an explicit standalone trace exporter, not global auto-instrumentation. The notebook supports either connection-string ingestion (when allowed) or Microsoft Entra ingestion. If local authentication is disabled, don't disable that policy. Assign your Azure CLI principal the `Monitoring Metrics Publisher` role scoped to the target Application Insights resource and set `TRACE_ENTRA=True` in the notebook. This passes `AzureCliCredential(process_timeout=30)` to the standalone exporter; see [exporter Entra authentication guidance](https://learn.microsoft.com/en-us/python/api/overview/azure/monitor-opentelemetry-exporter-readme?view=azure-python-preview). Both paths still require the linked resource's connection string. Storage uses Entra regardless.

```text
APPLICATIONINSIGHTS_CONNECTION_STRING=<existing linked resource connection string>
```

Set `PUBLISH_TRACE=True` in the notebook. After export, query the printed trace ID in Application Insights Logs:

```kusto
union isfuzzy=true requests, dependencies
| where operation_Id == "<trace-id>"
| project timestamp, name, duration, customDimensions
| order by timestamp asc
```

For a Log Analytics workspace query:

```kusto
union isfuzzy=true AppRequests, AppDependencies
| where OperationId == "<trace-id>"
| project TimeGenerated, Name, DurationMs, Properties
| order by TimeGenerated asc
```

A successful exporter flush does not prove ingestion; verify the actual query. The Foundry project can use the linked resource, but specialized Foundry agent trace display is not guaranteed for these generic manual spans. No hosted-agent or GenAI auto-instrumentation is introduced. Historical durations appear as attributes; live build spans measure real wall-clock time. Model usage events are not provider billing or inference latency. Span events may not all be visible in the chosen backend; local records retain the tool/usage timelines. Application Insights is not the evidence store.

## 3. Provision only Blob Storage

Use the dedicated notebook 18 resource group (review the tag and subscription first). This doesn't recreate the pool or rebuild ACR. The Bicep template creates one Standard_LRS StorageV2 account and private `migration-evidence` container, HTTPS/TLS 1.2+, disables shared key and anonymous blob access, and enables versioning and seven-day soft deletion. Public networking is enabled for the local lab with Entra authorization; partner environments should restrict networking, enforce retention and use appropriate encryption/data controls. Azure storage/telemetry costs are not measured here. Register Microsoft.Storage if needed.

```powershell
$d = Get-Content 'artifacts/azure-remote/mb-java-001/deployment.json' -Raw | ConvertFrom-Json
az account set --subscription $d.subscription
az group show --name $d.resource_group --query '{name:name,location:location,tags:tags}' -o json
# Check purpose=mb18-remote-lab before continuing.
az bicep build --file infra/observability/storage.bicep --stdout | Out-Null
az provider register --namespace Microsoft.Storage --wait
$out = az deployment group create `
    --resource-group $d.resource_group `
    --name mb19-storage `
    --template-file infra/observability/storage.bicep `
    --parameters location=$($d.location) `
    --query properties.outputs -o json | ConvertFrom-Json
if ($LASTEXITCODE -ne 0 -or -not $out.containerId.value) { throw 'Storage deployment failed' }
$objectId = az ad signed-in-user show --query id -o tsv
# Requires permission to assign scoped Azure RBAC roles.
az role assignment create --assignee-object-id $objectId --assignee-principal-type User `
    --role 'Storage Blob Data Contributor' --scope $out.containerId.value
$env:MIGRATION_EVIDENCE_ACCOUNT_URL = $out.accountUrl.value
az storage blob list --account-name $out.accountName.value --container-name migration-evidence --auth-mode login --output table
```

RBAC may take time to propagate. If the environment variable is not inherited by VS Code, place `MIGRATION_EVIDENCE_ACCOUNT_URL=<account-url>` in your ignored `.env`, restart the kernel, and rerun initialization. No storage account key/SAS required. `PUBLISH_BLOB=True` uploads only the reviewed local evidence ZIP. The code downloads it and verifies SHA256 and per-file hashes. Repeating with identical bytes reuses the blob. This is application-level create-only naming, not immutable storage; users with contributor access can delete/modify blobs. Preserve the receipt and apply production retention/immutability separately. Do not upload confidential source or logs without approval.

## 4. Optional Azure remote build-check bridge

If you deleted the session pool, recreate it independently using the existing image digest, environment and identity. This may start dedicated E16 node billing; don't run this merely to publish traces or blobs.

```powershell
.\infra\observability\recreate-pool.ps1
```

The script loads notebook 18's deployment record and the existing `mb18-base` deployment outputs, redeploys only `pool.bicep`, verifies key settings, scopes the current user role, backs up and refreshes `deployment.json`. It never calls `az acr build`. If the pool still exists with the original image/config, skip recreation and verify it in the notebook. If the script cannot find the existing base deployment or registry, stop and inspect rather than provisioning a duplicate stack. Azure resource names and role propagation must be verified in your subscription.

Set `RUN_BRIDGE=True`, `RUN_LIVE=False`, and run from the remote configuration cell. Reconstruct the pinned original source and saved patch and verify archive SHA256 against notebook 18. The bridge invokes the same `RemoteBuildChecker.check()` that the Copilot tool will call. Expected: PASS, one remote build, zero model calls. Cached bridge results are reused. A failed/interrupted bridge stays on disk; choose a new `BRIDGE_LABEL` only after investigating. The stop-response fix may return `requested`; use service lifecycle/logs to independently check session cleanup. Current pool capacity is one session, not a throughput benchmark.

## 5. Optional new live agent experiment

Only after the bridge is PASS, set `RUN_LIVE=True` and rerun from the remote configuration cell. This is a new run, not notebook 17 replay. It makes model calls, up to five remote development checks and one independent final evaluation; it is not required to finish the observability lab. Model deployment, objective, permissions, dependency catalog and tool interface are reused. Per-check remote deadline 600 s; worker build timeout remains 240 s. The outer agent timeout 1,200 s and SDK send timeout 1,140 s are not strict monetary limits; cancellation may wait for an in-flight bounded remote build. Review Azure quota and costs. The one-attempt directory guard prevents silently regenerating a candidate. Snapshots are saved locally before remote calls. Upload final live evidence with `PUBLISH_LIVE_BLOB=True` only after review; this is not yet automatic durable checkpointing during execution. For a failed infrastructure execution, keep checkpoints and recover separately rather than rerunning the agent.

## 6. Cleanup

Delete only the dedicated session pool when finished. The pool can incur compute charges while idle; stopping an individual session is insufficient. Review actual resource before destructive action:

```powershell
$d = Get-Content 'artifacts/azure-remote/mb-java-001/deployment.json' -Raw | ConvertFrom-Json
az account set --subscription $d.subscription
az resource show --ids $d.pool_id --api-version 2026-01-01
# After verifying the exact lab pool:
az resource delete --ids $d.pool_id --api-version 2026-01-01
```

Retain ACR, environment, identity, storage and linked App Insights as needed; these resources may incur separate costs. Do not delete the resource group if retaining evidence. No Azure execution, deployment, telemetry ingestion or storage round trip was validated from the authoring environment. Tests are offline and use mocks, including local span export. Bicep/PowerShell validation occurs in your environment. Existing acceptance limits remain: visible public tests, class headers, evidence forgery within the candidate sandbox, no official MigrationBench score, no full API preservation or billed cloud costs.

## References

- [Foundry tracing setup](https://learn.microsoft.com/en-us/azure/foundry/observability/how-to/trace-agent-setup)
- [Azure Monitor OpenTelemetry exporter](https://learn.microsoft.com/en-us/python/api/overview/azure/monitor-opentelemetry-exporter-readme?view=azure-python-preview)
- [Upload blobs with Python](https://learn.microsoft.com/en-us/azure/storage/blobs/storage-blob-upload-python)
- [Custom container sessions and Stop Session API](https://learn.microsoft.com/en-us/azure/container-apps/sessions-custom-container)
