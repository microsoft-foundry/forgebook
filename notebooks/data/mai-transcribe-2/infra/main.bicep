targetScope = 'subscription'

@minLength(1)
@maxLength(64)
@description('azd environment name, used for the resource group and resource names.')
param environmentName string

@minLength(1)
@description('Azure region for all resources.')
param location string

var tags = { 'azd-env-name': environmentName }
var suffix = take(uniqueString(subscription().id, environmentName, location), 6)

resource rg 'Microsoft.Resources/resourceGroups@2024-03-01' = {
  name: 'rg-${environmentName}'
  location: location
  tags: tags
}

module logs 'br/public:avm/res/operational-insights/workspace:0.16.2' = {
  scope: rg
  params: {
    name: 'log-${suffix}'
    location: location
    tags: tags
  }
}

module identity 'br/public:avm/res/managed-identity/user-assigned-identity:0.6.0' = {
  scope: rg
  params: {
    name: 'id-web-${suffix}'
    location: location
    tags: tags
  }
}

module stack 'br/public:avm/ptn/azd/container-apps-stack:0.4.0' = {
  scope: rg
  params: {
    containerAppsEnvironmentName: 'cae-${suffix}'
    containerRegistryName: 'cr${uniqueString(subscription().id, environmentName, location)}'
    logAnalyticsWorkspaceName: logs.outputs.name
    acrSku: 'Basic'
    publicNetworkAccess: 'Enabled'
    zoneRedundant: false
    location: location
    tags: tags
  }
}

// One replica keeps each browser's Gradio session on the same server.
module web 'br/public:avm/ptn/azd/acr-container-app:0.5.0' = {
  scope: rg
  params: {
    name: 'ca-web-${suffix}'
    location: location
    tags: union(tags, { 'azd-service-name': 'web' })
    containerAppsEnvironmentName: stack.outputs.environmentName
    containerRegistryName: stack.outputs.registryName
    identityName: identity.outputs.name
    principalId: identity.outputs.principalId
    userAssignedIdentityResourceId: identity.outputs.resourceId
    targetPort: 7860
    ingressAllowInsecure: false
    containerCpuCoreCount: '1.0'
    containerMemory: '2.0Gi'
    containerMinReplicas: 0
    containerMaxReplicas: 1
  }
}

output AZURE_RESOURCE_GROUP string = rg.name
output AZURE_CONTAINER_REGISTRY_ENDPOINT string = stack.outputs.registryLoginServer
output WEB_URL string = web.outputs.uri
