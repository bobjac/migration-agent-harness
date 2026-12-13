param([string]$Deployment = 'artifacts/azure-remote/mb-java-001/deployment.json', [string]$ExecutorObjectId = '')
$ErrorActionPreference = 'Stop'
function AzJson { $r = & az @args --only-show-errors -o json; if ($LASTEXITCODE -ne 0) { throw "Azure CLI failed: $($args[0..1] -join ' ')" }; $r -join "`n" | ConvertFrom-Json }
function AzRun { & az @args --only-show-errors; if ($LASTEXITCODE -ne 0) { throw "Azure CLI failed: $($args[0..1] -join ' ')" } }
$path = (Resolve-Path $Deployment).Path
$d = Get-Content $path -Raw | ConvertFrom-Json
AzRun account set --subscription $d.subscription
$group = AzJson group show --name $d.resource_group
if ($group.tags.purpose -ne 'mb18-remote-lab' -or $group.location -ne $d.location) { throw 'Not the dedicated notebook 18 lab' }
if ($d.image -notmatch '^([a-z0-9]+\.azurecr\.io)/java-executor@sha256:[a-f0-9]{64}$') { throw 'Invalid immutable image reference' }
$server = $Matches[1]
$base = (AzJson deployment group show --resource-group $d.resource_group --name mb18-base).properties.outputs
if ($base.loginServer.value -ne $server) { throw 'Registry mismatch' }
if (-not $ExecutorObjectId) { $ExecutorObjectId = (AzJson ad signed-in-user show).id }
if (-not $ExecutorObjectId) { throw 'Need Entra executor object ID' }
$template = Join-Path $PSScriptRoot '../remote-execution/pool.bicep'
$pool = (AzJson deployment group create --resource-group $d.resource_group --name mb19-pool --template-file $template --parameters location=$($d.location) image=$($d.image) registryServer=$server identityId=$($base.identityId.value) environmentId=$($base.environmentId.value)).properties.outputs
$assignments = @(AzJson role assignment list --scope $pool.poolId.value --assignee-object-id $ExecutorObjectId --fill-principal-name false --role 'Azure ContainerApps Session Executor')
if (-not ($assignments | Where-Object { $_.scope -eq $pool.poolId.value })) { AzRun role assignment create --scope $pool.poolId.value --assignee-object-id $ExecutorObjectId --assignee-principal-type User --role 'Azure ContainerApps Session Executor' }
$live = AzJson resource show --ids $pool.poolId.value --api-version 2026-01-01
if ($live.properties.provisioningState -ne 'Succeeded' -or $live.properties.sessionNetworkConfiguration.status -ne 'EgressDisabled' -or $live.properties.customContainerTemplate.containers[0].image -ne $d.image -or @($live.properties.managedIdentitySettings).Count -ne 1 -or $live.properties.managedIdentitySettings[0].lifecycle -ne 'None') { throw 'Pool verification failed' }
$d.pool_id = $pool.poolId.value
$d.endpoint = $pool.endpoint.value
$d.node_count = $live.properties.nodeCount
$d.provisioned_utc = (Get-Date).ToUniversalTime().ToString('o')
# Preserve the historical deployment record before replacement.
Copy-Item $path "$path.$([DateTime]::UtcNow.ToString('yyyyMMddHHmmss')).bak"
$tmp = Join-Path (Split-Path $path -Parent) ('.' + [Guid]::NewGuid().ToString('N').Substring(0,8) + '.tmp')
$d | ConvertTo-Json -Depth 8 | Set-Content $tmp -Encoding UTF8
Move-Item $tmp $path -Force
Write-Host 'Pool ready; no ACR rebuild. Wait for RBAC propagation if needed. Delete pool after lab.'
