param(
    [Parameter(Mandatory=$true)][string]$SubscriptionId,
    [Parameter(Mandatory=$true)][string]$Context,
    [string]$ResourceGroup = 'rg-migration-harness-remote-lab',
    [string]$Location = 'westus2',
    [string]$ExecutorObjectId = ''
)
$ErrorActionPreference = 'Stop'
function AzJson {
    $result = & az @args --only-show-errors -o json
    if ($LASTEXITCODE -ne 0) { throw "Azure CLI command failed: $($args[0..1] -join ' ')" }
    return ($result -join "`n" | ConvertFrom-Json)
}
function AzRun {
    & az @args --only-show-errors
    if ($LASTEXITCODE -ne 0) { throw "Azure CLI command failed: $($args[0..1] -join ' ')" }
}
$ctx = (Resolve-Path $Context).Path
$tag = Split-Path $ctx -Leaf
if ($tag -notmatch '^context-[a-f0-9]{16}$') { throw 'Use context directory printed by notebook 18' }
foreach ($item in @('Dockerfile','worker.py','original/pom.xml','control/pom.xml')) {
    if (-not (Test-Path (Join-Path $ctx $item))) { throw "Missing context item $item" }
}
$record = Get-Content (Join-Path (Split-Path $ctx -Parent) "$tag.json") -Raw | ConvertFrom-Json
$actual = @(Get-ChildItem $ctx -File -Recurse -Force)
$expected = @($record.files.PSObject.Properties)
if ($actual.Count -ne $expected.Count) { throw 'Build context file count changed' }
foreach ($p in $expected) {
    $file = Join-Path $ctx $p.Name
    if (-not (Test-Path $file -PathType Leaf) -or (Get-FileHash $file -Algorithm SHA256).Hash.ToLower() -ne $p.Value) { throw "Context changed: $($p.Name)" }
}
AzRun account set --subscription $SubscriptionId
$account = AzJson account show
if ($account.id -ne $SubscriptionId) { throw 'Specify the subscription GUID, not its display name' }
if (-not $ExecutorObjectId) { $ExecutorObjectId = (AzJson ad signed-in-user show).id }
if (-not $ExecutorObjectId) { throw 'Supply your Entra object ID using -ExecutorObjectId' }
foreach ($provider in @('Microsoft.App','Microsoft.ContainerRegistry','Microsoft.ManagedIdentity')) {
    AzRun provider register --namespace $provider --wait
}
$exists = & az group exists --name $ResourceGroup --only-show-errors
if ($LASTEXITCODE -ne 0) { throw 'Resource group existence check failed' }
if ($exists -eq 'true') {
    $existing = AzJson group show --name $ResourceGroup
    if ($existing.tags.purpose -ne 'mb18-remote-lab' -or $existing.location -ne $Location) { throw 'Refusing to modify an unrelated resource group or different region' }
} else {
    AzRun group create --name $ResourceGroup --location $Location --tags purpose=mb18-remote-lab
}
$base = (AzJson deployment group create --resource-group $ResourceGroup --name mb18-base --template-file (Join-Path $PSScriptRoot 'base.bicep') --parameters location=$Location).properties.outputs
$acr = $base.acrName.value
$server = $base.loginServer.value
$registryState = AzJson acr show --name $acr --resource-group $ResourceGroup
if ($registryState.roleAssignmentMode -ne 'LegacyRegistryPermissions') { throw 'This lab requires its dedicated registry to use RBAC Registry Permissions for AcrPull and Quick Build. Do not change a shared registry.' }
$repo = "java-executor:$tag"
# Always build from trusted, reviewed context. ACR Tasks needs no local Docker.
# Logs may include public source/dependency diagnostics. Keep them local.
Push-Location $ctx

try {
    Write-Host "Building from: $(Get-Location)"

    if (-not (Test-Path ".\Dockerfile" -PathType Leaf)) {
        throw "Dockerfile missing from build context"
    }

    & az acr build `
        --registry $acr `
        --image $repo `
        --platform linux/amd64 `
        --file Dockerfile `
        --only-show-errors `
        .

    if ($LASTEXITCODE -ne 0) {
        throw 'ACR build failed; do not deploy pool'
    }
}
finally {
    Pop-Location
}
$digest = (AzJson acr repository show --name $acr --image $repo).digest
if ($digest -notmatch '^sha256:[a-f0-9]{64}$') { throw 'Cannot resolve final image digest' }
$image = "$server/java-executor@$digest"
$pool = (AzJson deployment group create --resource-group $ResourceGroup --name mb18-pool --template-file (Join-Path $PSScriptRoot 'pool.bicep') --parameters location=$Location image=$image registryServer=$server identityId=$($base.identityId.value) environmentId=$($base.environmentId.value)).properties.outputs
$poolId = $pool.poolId.value
# Role assignment may need Owner / User Access Administrator / RBAC administrator rights.
# Reuse existing scoped assignment if present.
$assignments = @(AzJson role assignment list --scope $poolId --assignee-object-id $ExecutorObjectId --fill-principal-name false --role 'Azure ContainerApps Session Executor')
if ($assignments.Count -eq 0 -or -not ($assignments | Where-Object { $_.scope -eq $poolId })) {
    AzRun role assignment create --assignee-object-id $ExecutorObjectId --assignee-principal-type User --role 'Azure ContainerApps Session Executor' --scope $poolId
}
$live = AzJson resource show --ids $poolId --api-version 2026-01-01
if ($live.properties.provisioningState -ne 'Succeeded' -or $live.properties.sessionNetworkConfiguration.status -ne 'EgressDisabled' -or $live.properties.customContainerTemplate.containers[0].image -ne $image) { throw 'Pool state/image/egress verification failed' }
if (@($live.properties.managedIdentitySettings).Count -ne 1 -or $live.properties.managedIdentitySettings[0].lifecycle -ne 'None') { throw 'Managed identity exposure policy mismatch' }
$deployment = [ordered]@{
    subscription=$SubscriptionId; resource_group=$ResourceGroup; location=$Location; context=$tag;
    image=$image; digest=$digest; pool_id=$poolId; endpoint=$pool.endpoint.value;
    node_count=$live.properties.nodeCount; egress='EgressDisabled'; identity_lifecycle='None';
    provisioned_utc=(Get-Date).ToUniversalTime().ToString('o')
}
$path = Join-Path (Split-Path $ctx -Parent) 'deployment.json'
$deployment | ConvertTo-Json -Depth 8 | Set-Content -Path $path -Encoding UTF8
Write-Host "Deployment record: $path"
Write-Host 'Pool may incur dedicated E16 node charges while idle. Delete the pool after the lab.'
