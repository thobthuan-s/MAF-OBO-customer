// Second agent for the egress demo: an Azure Bot for its own Bot app, pointing at the egress-controlled app, with Teams
// and the SSO connection (AAD v2 with federated credentials, no secret). Mirrors the bot in infra/resources.bicep.
targetScope = 'resourceGroup'

param name string
param displayName string
param botAppId string
param blueprintAppId string
@description('Must match the Bot app federated credential subject (OAUTH_UNIQUE_ID).')
param oauthUniqueId string
param oauthConnectionName string = 'AgentSso'
@description('Host name of the agent app, without https://.')
param appHost string
param tenantId string = tenant().tenantId

var loginUri = replace(replace('${environment().authentication.loginEndpoint}#', '/#', ''), '#', '')

resource bot 'Microsoft.BotService/botServices@2022-09-15' = {
  name: name
  location: 'global'
  kind: 'azurebot'
  sku: { name: 'F0' }
  properties: {
    displayName: displayName
    endpoint: 'https://${appHost}/api/messages'
    msaAppId: botAppId
    msaAppType: 'SingleTenant'
    msaAppTenantId: tenantId
  }
}

resource teams 'Microsoft.BotService/botServices/channels@2022-09-15' = {
  parent: bot
  name: 'MsTeamsChannel'
  location: 'global'
  properties: {
    channelName: 'MsTeamsChannel'
    properties: { isEnabled: true }
  }
}

resource sso 'Microsoft.BotService/botServices/connections@2022-09-15' = {
  parent: bot
  name: oauthConnectionName
  location: 'global'
  properties: {
    serviceProviderId: 'c00b44ab-5e16-c44c-af26-2fd5bc55eb18'
    serviceProviderDisplayName: 'AAD v2 with Federated Credentials'
    clientId: botAppId
    scopes: 'api://${blueprintAppId}/access_agent_as_user'
    parameters: [
      { key: 'UniqueIdentifier', value: oauthUniqueId }
      { key: 'TokenExchangeUrl', value: 'api://botid-${botAppId}' }
      { key: 'TenantId', value: tenantId }
      { key: 'LoginUri', value: loginUri }
    ]
  }
}

output endpoint string = bot.properties.endpoint
