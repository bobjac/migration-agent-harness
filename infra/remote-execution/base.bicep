param location string = resourceGroup().location
var suffix = uniqueString(resourceGroup().id)
resource acr 'Microsoft.ContainerRegistry/registries@2025-11-01' = {
  name: 'mb18${suffix}'
  location: location
  sku: { name: 'Basic' }
  properties: {
    adminUserEnabled: false
    roleAssignmentMode: 'LegacyRegistryPermissions'
  }
}
resource identity 'Microsoft.ManagedIdentity/userAssignedIdentities@2023-01-31' = {
  name: 'mb18-acr-pull'
  location: location
}
resource pull 'Microsoft.Authorization/roleAssignments@2022-04-01' = {
  name: guid(acr.id, identity.id, 'AcrPull')
  scope: acr
  properties: {
    principalId: identity.properties.principalId
    principalType: 'ServicePrincipal'
    roleDefinitionId: subscriptionResourceId('Microsoft.Authorization/roleDefinitions', '7f951dda-4ed3-4680-a7ca-43fe172d538d')
  }
}
resource env 'Microsoft.App/managedEnvironments@2024-03-01' = {
  name: 'mb18-env'
  location: location
  properties: {
    workloadProfiles: [
      { name: 'Consumption', workloadProfileType: 'Consumption' }
    ]
    appLogsConfiguration: { destination: 'azure-monitor' }
  }
}
output acrName string = acr.name
output loginServer string = acr.properties.loginServer
output identityId string = identity.id
output environmentId string = env.id
