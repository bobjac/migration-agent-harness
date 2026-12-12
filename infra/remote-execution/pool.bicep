param location string = resourceGroup().location
param image string
param registryServer string
param identityId string
param environmentId string
resource pool 'Microsoft.App/sessionPools@2026-01-01' = {
  name: 'mb18java'
  location: location
  identity: {
    type: 'UserAssigned'
    userAssignedIdentities: { '${identityId}': {} }
  }
  properties: {
    environmentId: environmentId
    poolManagementType: 'Dynamic'
    containerType: 'CustomContainer'
    scaleConfiguration: {
      maxConcurrentSessions: 1
      readySessionInstances: 1
    }
    dynamicPoolConfiguration: {
      lifecycleConfiguration: {
        lifecycleType: 'Timed'
        cooldownPeriodInSeconds: 600
      }
    }
    sessionNetworkConfiguration: { status: 'EgressDisabled' }
    managedIdentitySettings: [
      { identity: identityId, lifecycle: 'None' }
    ]
    customContainerTemplate: {
      registryCredentials: { server: registryServer, identity: identityId }
      ingress: { targetPort: 8080 }
      containers: [
        {
          name: 'executor'
          image: image
          resources: { cpu: 2, memory: '4Gi' }
        }
      ]
    }
  }
}
output poolId string = pool.id
output endpoint string = pool.properties.poolManagementEndpoint
