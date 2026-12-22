// Egress control for MAF-OBO: Azure Firewall Basic with an FQDN allow list (security/platform team).
// Deploy for a demo and delete afterwards (see docs/EGRESS-CONTROL.md); network.bicep's route keeps pointing here, so
// while the firewall is absent the agent has no outbound access.
// Anything not listed below is denied and logged in AZFWApplicationRule / AZFWNetworkRule.
targetScope = 'resourceGroup'

param location string = resourceGroup().location
param namePrefix string = 'mafobo-egress'
param vnetName string = 'vnet-${namePrefix}'
@description('Address range of the Container Apps subnet (the only allowed source).')
param sourcePrefix string = '10.60.0.0/24'
@description('Log Analytics workspace resource ID for firewall logs (resource-specific AZFW* tables).')
param logAnalyticsWorkspaceId string
@description('Your container registry login server, for example myacr.azurecr.io.')
param containerRegistry string

@description('Destinations the agent itself needs. Every MCP server must sit behind one of the approved gateways.')
param agentFqdns array = [
  'login.microsoftonline.com'
  'graph.microsoft.com'
  'agent365.svc.cloud.microsoft'
  '*.ai.gateway.azure.com'
  '*.openai.azure.com'
  '*.botframework.com'
  'smba.trafficmanager.net'
  'www.microsoft.com'
  'azure.microsoft.com'
]

// Required by Container Apps itself (learn.microsoft.com/azure/container-apps/use-azure-firewall).
var platformFqdns = [
  'mcr.microsoft.com'
  '*.data.mcr.microsoft.com'
  'packages.aks.azure.com'
  'acs-mirror.azureedge.net'
  containerRegistry
  '*.blob.core.windows.net'
  'login.microsoft.com'
  '*.identity.azure.net'
  '*.login.microsoftonline.com'
  '*.login.microsoft.com'
]

resource vnet 'Microsoft.Network/virtualNetworks@2024-05-01' existing = {
  name: vnetName
}

resource dataIp 'Microsoft.Network/publicIPAddresses@2024-05-01' = {
  name: 'pip-${namePrefix}-fw'
  location: location
  sku: { name: 'Standard' }
  properties: { publicIPAllocationMethod: 'Static' }
}

resource managementIp 'Microsoft.Network/publicIPAddresses@2024-05-01' = {
  name: 'pip-${namePrefix}-fw-mgmt'
  location: location
  sku: { name: 'Standard' }
  properties: { publicIPAllocationMethod: 'Static' }
}

resource policy 'Microsoft.Network/firewallPolicies@2024-05-01' = {
  name: 'afwp-${namePrefix}'
  location: location
  properties: {
    sku: { tier: 'Basic' }
  }
}

resource rules 'Microsoft.Network/firewallPolicies/ruleCollectionGroups@2024-05-01' = {
  parent: policy
  name: 'egress-allow-list'
  properties: {
    priority: 200
    ruleCollections: [
      {
        ruleCollectionType: 'FirewallPolicyFilterRuleCollection'
        name: 'allow-approved-destinations'
        priority: 200
        action: { type: 'Allow' }
        rules: [
          {
            ruleType: 'ApplicationRule'
            name: 'agent-dependencies'
            sourceAddresses: [sourcePrefix]
            protocols: [{ protocolType: 'Https', port: 443 }]
            targetFqdns: agentFqdns
          }
          {
            ruleType: 'ApplicationRule'
            name: 'container-apps-platform'
            sourceAddresses: [sourcePrefix]
            protocols: [{ protocolType: 'Https', port: 443 }]
            targetFqdns: platformFqdns
          }
        ]
      }
    ]
  }
}

resource firewall 'Microsoft.Network/azureFirewalls@2024-05-01' = {
  name: 'afw-${namePrefix}'
  location: location
  dependsOn: [rules]
  properties: {
    sku: { name: 'AZFW_VNet', tier: 'Basic' }
    firewallPolicy: { id: policy.id }
    ipConfigurations: [
      {
        name: 'data'
        properties: {
          subnet: { id: '${vnet.id}/subnets/AzureFirewallSubnet' }
          publicIPAddress: { id: dataIp.id }
        }
      }
    ]
    managementIpConfiguration: {
      name: 'management'
      properties: {
        subnet: { id: '${vnet.id}/subnets/AzureFirewallManagementSubnet' }
        publicIPAddress: { id: managementIp.id }
      }
    }
  }
}

resource diagnostics 'Microsoft.Insights/diagnosticSettings@2021-05-01-preview' = {
  name: 'to-log-analytics'
  scope: firewall
  properties: {
    workspaceId: logAnalyticsWorkspaceId
    logAnalyticsDestinationType: 'Dedicated'
    logs: [{ categoryGroup: 'allLogs', enabled: true }]
  }
}

output firewallPrivateIp string = firewall.properties.ipConfigurations[0].properties.privateIPAddress
output firewallPublicIp string = dataIp.properties.ipAddress
