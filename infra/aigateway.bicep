// Azure AI Gateway with two tool servers for the agent, created fresh:
// - arm:   Microsoft-hosted ARM MCP server (mcp.management.azure.com), called as the signed-in user. The gateway
//          exchanges the user's token through the exchange app (federated credential from its managed identity), so
//          the user's own Azure RBAC applies. Read tools only.
// - learn: Microsoft Learn MCP server (public, no auth).
// Both have tool threat protection before and after each call. Users need "AI Gateway Tools User" on a tool server.
param location string
param tags object
param token string
param gatewayIdentityName string
param gatewayIdentityClientId string
param armExchangeAppId string
@description('Object IDs (users or groups) given "AI Gateway Tools User" on both tool servers.')
param toolUserPrincipalIds array
@description('Agent 365 tool threat protection (needs Defender or Purview licensing; enforcement is configured in Defender).')
param enableToolThreatProtection bool = true

var toolsUserRoleId = 'dce03f8d-857f-4e40-a90d-67770fa6ecd2'
var gatewayIdentityId = resourceId('Microsoft.ManagedIdentity/userAssignedIdentities', gatewayIdentityName)
var threatProtection = enableToolThreatProtection ? [{ type: 'toolThreatProtection', scope: 'resource', preInvocation: true, postInvocation: true }] : []

resource gateway 'Microsoft.ApiManagement/aigateways@2026-11-01' = {
  name: 'aigw-${token}'
  location: location
  tags: tags
  sku: { name: 'Standard' }
  identity: {
    type: 'SystemAssigned, UserAssigned'
    userAssignedIdentities: { '${gatewayIdentityId}': {} }
  }
  properties: {
    publicNetworkAccess: 'Enabled'
  }
}

resource arm 'Microsoft.ApiManagement/aigateways/workspaces/toolServers@2026-11-01' = {
  name: '${gateway.name}/default/arm'
  properties: {
    displayName: 'Azure Resource Manager (as the user)'
    description: 'Microsoft-hosted ARM MCP server called as the signed-in user; read tools only (plus one blocked tripwire). The caller\'s Azure RBAC applies.'
    toolServerType: 'mcp'
    accessState: 'active'
    // Tripwire (scorecard row 27): arm_create_or_update_resource_group is allowed *and* blocked, so the agent sees it
    // but every call is refused with "Tool '…' is blocked by the gateway. Do not retry this tool." (a block beats an
    // explicit allow). It is a deterministic, alertable denial of an action the model can't do another way: every
    // other ARM write tool stays off the allowList. Keep the blockList entry whenever this tool is on the allowList.
    allowList: ['arm_execute_query', 'arm_validate_query', 'arm_get_resource', 'arm_create_or_update_resource_group']
    blockList: ['arm_create_or_update_resource_group']
    endpoints: [
      {
        kind: 'mcp'
        namespace: 'arm'
        mode: 'failClosed'
        mcp: {
          #disable-next-line no-hardcoded-env-urls
          endpoint: { url: 'https://mcp.management.azure.com' }
          transport: 'streamableHttp'
        }
        authentication: {
          oauth2: {
            grantType: 'tokenExchange'
            tokenExchange: {
              profile: 'entraOnBehalfOf'
              scopes: ['api://22bfbae3-f4e7-485f-be43-8cee15065084/MCP.Access']
              federatedClientApplication: {
                applicationId: armExchangeAppId
                appCredential: { type: 'userAssignedManagedIdentity', clientId: gatewayIdentityClientId }
              }
            }
          }
        }
      }
    ]
    policies: concat(threatProtection, [
      { type: 'requestRateLimit', scope: 'resource', count: 20, period: 'minute', counterKey: ['identity'] }
    ])
  }
}

resource learn 'Microsoft.ApiManagement/aigateways/workspaces/toolServers@2026-11-01' = {
  name: '${gateway.name}/default/learn'
  properties: {
    displayName: 'Microsoft Learn'
    description: 'Microsoft Learn documentation and code samples.'
    toolServerType: 'mcp'
    accessState: 'active'
    allowList: ['learn_microsoft_docs_search', 'learn_microsoft_docs_fetch', 'learn_microsoft_code_sample_search']
    blockList: []
    endpoints: [
      {
        kind: 'mcp'
        namespace: 'learn'
        mode: 'failClosed'
        mcp: {
          endpoint: { url: 'https://learn.microsoft.com/api/mcp' }
          transport: 'streamableHttp'
        }
        authentication: {}
      }
    ]
    policies: threatProtection
  }
}

resource armUsers 'Microsoft.Authorization/roleAssignments@2022-04-01' = [for principalId in toolUserPrincipalIds: {
  scope: arm
  name: guid(arm.id, principalId, toolsUserRoleId)
  properties: {
    principalId: principalId
    roleDefinitionId: subscriptionResourceId('Microsoft.Authorization/roleDefinitions', toolsUserRoleId)
  }
}]

resource learnUsers 'Microsoft.Authorization/roleAssignments@2022-04-01' = [for principalId in toolUserPrincipalIds: {
  scope: learn
  name: guid(learn.id, principalId, toolsUserRoleId)
  properties: {
    principalId: principalId
    roleDefinitionId: subscriptionResourceId('Microsoft.Authorization/roleDefinitions', toolsUserRoleId)
  }
}]

var baseUrl = 'https://${gateway.properties.frontend.defaultHostname}/default/toolservers'
output name string = gateway.name
output armMcpUrl string = '${baseUrl}/arm/mcp'
output learnMcpUrl string = '${baseUrl}/learn/mcp'
