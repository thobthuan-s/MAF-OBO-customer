// Egress control for MAF-OBO: a Container Apps workload-profile environment injected into the controlled subnet
// (network.bicep). Its outbound traffic follows the subnet's route table to the firewall; the agent's code and settings
// can't change that. The network type of an environment is fixed at creation, so an existing environment can't be moved.
targetScope = 'resourceGroup'

param location string = resourceGroup().location
param name string = 'cae-mafobo-egress'
@description('Subnet ID from network.bicep (output containerAppsSubnetId).')
param infrastructureSubnetId string
@description('Log Analytics workspace resource ID for container logs.')
param logAnalyticsWorkspaceId string

resource workspace 'Microsoft.OperationalInsights/workspaces@2023-09-01' existing = {
  name: last(split(logAnalyticsWorkspaceId, '/'))
  scope: resourceGroup(split(logAnalyticsWorkspaceId, '/')[2], split(logAnalyticsWorkspaceId, '/')[4])
}

resource environment 'Microsoft.App/managedEnvironments@2025-01-01' = {
  name: name
  location: location
  properties: {
    vnetConfiguration: {
      infrastructureSubnetId: infrastructureSubnetId
      internal: false
    }
    workloadProfiles: [{ name: 'Consumption', workloadProfileType: 'Consumption' }]
    appLogsConfiguration: {
      destination: 'log-analytics'
      logAnalyticsConfiguration: {
        customerId: workspace.properties.customerId
        sharedKey: workspace.listKeys().primarySharedKey
      }
    }
  }
}

output environmentId string = environment.id
output defaultDomain string = environment.properties.defaultDomain
output staticIp string = environment.properties.staticIp
