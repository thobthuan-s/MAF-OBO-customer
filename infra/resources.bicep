// Resource-group resources for MAF-OBO, all created fresh: Container App (with the preprovisioned managed identity),
// registry, logs, Microsoft Foundry resource + project + model, and the Azure Bot (Teams channel + SSO OAuth connection, no secrets).
param environmentName string
param location string
param tags object
param agentName string
param tenantId string
param managedIdentityName string
param managedIdentityPrincipalId string
param managedIdentityClientId string
param blueprintAppId string
param agentIdentityAppId string
param botAppId string
param oauthUniqueId string
param oauthConnectionName string
param foundryLocation string
param modelName string
param modelVersion string
param modelCapacity int
param reasoningEffort string
param aiGatewayLearnMcpUrl string
param aiGatewayArmMcpUrl string
param workiqServers string
param mcpWriteTools string
param mcpApprovalTools string
param otelSensitiveData bool
param mafOboImage string

var token = toLower(uniqueString(subscription().id, resourceGroup().id, environmentName))
var acrPullRoleId = '7f951dda-4ed3-4680-a7ca-43fe172d538d'
var openAiUserRoleId = '5e0bd9bd-7b93-4f28-af87-19fc36ad61bd'
// Teams SSO hands the Bot a user token for the Blueprint; the agent exchanges it (Agent ID OBO).
var blueprintScope = 'api://${blueprintAppId}/access_agent_as_user'
var loginUri = replace(replace('${environment().authentication.loginEndpoint}#', '/#', ''), '#', '')

// Created by the preprovision script (its federated credentials must exist before the Bot and Blueprint use it).
var identityId = resourceId('Microsoft.ManagedIdentity/userAssignedIdentities', managedIdentityName)

resource logs 'Microsoft.OperationalInsights/workspaces@2023-09-01' = {
  name: 'log-${token}'
  location: location
  tags: tags
  properties: {
    sku: { name: 'PerGB2018' }
    retentionInDays: 30
  }
}

resource registry 'Microsoft.ContainerRegistry/registries@2023-07-01' = {
  name: 'acr${token}'
  location: location
  tags: tags
  sku: { name: 'Basic' }
  properties: { adminUserEnabled: false }
}

resource acrPull 'Microsoft.Authorization/roleAssignments@2022-04-01' = {
  scope: registry
  name: guid(registry.id, managedIdentityPrincipalId, acrPullRoleId)
  properties: {
    principalId: managedIdentityPrincipalId
    principalType: 'ServicePrincipal'
    roleDefinitionId: subscriptionResourceId('Microsoft.Authorization/roleDefinitions', acrPullRoleId)
  }
}

// Microsoft Foundry resource (AIServices, project management on) + project + model deployment, created fresh for
// this environment. Keyless: the agent's managed identity gets Cognitive Services OpenAI User; local auth is off.
resource foundry 'Microsoft.CognitiveServices/accounts@2025-06-01' = {
  name: 'aif-${token}'
  location: foundryLocation
  tags: tags
  kind: 'AIServices'
  sku: { name: 'S0' }
  identity: { type: 'SystemAssigned' }
  properties: {
    customSubDomainName: 'aif-${token}'
    allowProjectManagement: true
    disableLocalAuth: true
    publicNetworkAccess: 'Enabled'
  }
}

resource project 'Microsoft.CognitiveServices/accounts/projects@2025-06-01' = {
  parent: foundry
  name: 'proj-${token}'
  location: foundryLocation
  tags: tags
  identity: { type: 'SystemAssigned' }
  properties: {
    displayName: agentName
    description: '${agentName} (Agent 365 custom engine agent)'
  }
}

resource model 'Microsoft.CognitiveServices/accounts/deployments@2025-06-01' = {
  parent: foundry
  name: modelName
  dependsOn: [project]
  sku: {
    name: 'GlobalStandard'
    capacity: modelCapacity
  }
  properties: {
    model: {
      format: 'OpenAI'
      name: modelName
      version: modelVersion
    }
  }
}

resource openAiUser 'Microsoft.Authorization/roleAssignments@2022-04-01' = {
  scope: foundry
  name: guid(foundry.id, managedIdentityPrincipalId, openAiUserRoleId)
  properties: {
    principalId: managedIdentityPrincipalId
    principalType: 'ServicePrincipal'
    roleDefinitionId: subscriptionResourceId('Microsoft.Authorization/roleDefinitions', openAiUserRoleId)
  }
}

var openAiEndpoint = 'https://${foundry.properties.customSubDomainName}.openai.azure.com/'

resource appEnvironment 'Microsoft.App/managedEnvironments@2024-03-01' = {
  name: 'cae-${token}'
  location: location
  tags: tags
  properties: {
    appLogsConfiguration: {
      destination: 'log-analytics'
      logAnalyticsConfiguration: {
        customerId: logs.properties.customerId
        sharedKey: logs.listKeys().primarySharedKey
      }
    }
  }
}

var settings = {
  TENANT_ID: tenantId
  AGENT_NAME: agentName
  AGENT_DESCRIPTION: '${agentName} assistant acting on behalf of the signed-in user'
  BLUEPRINT_APP_ID: blueprintAppId
  AGENT_IDENTITY_APP_ID: agentIdentityAppId
  MANAGED_IDENTITY_CLIENT_ID: managedIdentityClientId
  AZURE_OPENAI_ENDPOINT: openAiEndpoint
  AZURE_OPENAI_DEPLOYMENT: modelName
  AZURE_OPENAI_API: 'responses'
  MODEL_REASONING_EFFORT: reasoningEffort
  HISTORY_TOKEN_BUDGET: '32000'
  // Microsoft 365 Agents SDK: Bot channel auth with the managed identity (federated credential on the Bot app).
  CONNECTIONS__SERVICE_CONNECTION__SETTINGS__CLIENTID: botAppId
  CONNECTIONS__SERVICE_CONNECTION__SETTINGS__TENANTID: tenantId
  CONNECTIONS__SERVICE_CONNECTION__SETTINGS__AUTHTYPE: 'FederatedCredentials'
  CONNECTIONS__SERVICE_CONNECTION__SETTINGS__FEDERATEDCLIENTID: managedIdentityClientId
  CONNECTIONSMAP__0__SERVICEURL: '*'
  CONNECTIONSMAP__0__CONNECTION: 'SERVICE_CONNECTION'
  AGENTAPPLICATION__USERAUTHORIZATION__HANDLERS__SSO__SETTINGS__AZUREBOTOAUTHCONNECTIONNAME: oauthConnectionName
  AGENTAPPLICATION__USERAUTHORIZATION__HANDLERS__SSO__SETTINGS__TITLE: 'Sign in to ${agentName}'
  AGENTAPPLICATION__USERAUTHORIZATION__HANDLERS__SSO__SETTINGS__TEXT: 'Sign in so ${agentName} can work with your access.'
  ENABLE_PURVIEW: 'true'
  PURVIEW_APP_NAME: agentName
  PURVIEW_NEW_MESSAGES_ONLY: 'true'
  ENABLE_A365_OBSERVABILITY: 'true'
  ENABLE_A365_OBSERVABILITY_EXPORTER: 'true'
  A365_OBSERVABILITY_LOG_LEVEL: 'INFO'
  OTEL_ENABLE_SENSITIVE_DATA: string(otelSensitiveData)
  ENABLE_WORKIQ: 'true'
  WORKIQ_SERVERS: workiqServers
  MCP_WRITE_TOOLS: mcpWriteTools
  MCP_APPROVAL_TOOLS: mcpApprovalTools
  AI_GATEWAY_LEARN_MCP_URL: aiGatewayLearnMcpUrl
  AI_GATEWAY_ARM_MCP_URL: aiGatewayArmMcpUrl
  // Matches the gateway allowList in aigateway.bicep, including the blocked tripwire tool (scorecard row 27).
  AI_GATEWAY_ARM_ALLOWED_TOOLS: 'arm_execute_query,arm_validate_query,arm_get_resource,arm_create_or_update_resource_group'
  LOG_LEVEL: 'INFO'
  PORT: '8080'
}

resource app 'Microsoft.App/containerApps@2024-03-01' = {
  name: 'ca-${token}'
  location: location
  tags: union(tags, { 'azd-service-name': 'maf-obo' })
  identity: {
    type: 'UserAssigned'
    userAssignedIdentities: { '${identityId}': {} }
  }
  dependsOn: [acrPull]
  properties: {
    managedEnvironmentId: appEnvironment.id
    configuration: {
      ingress: {
        external: true
        targetPort: 8080
        transport: 'auto'
      }
      registries: [
        {
          server: registry.properties.loginServer
          identity: identityId
        }
      ]
    }
    template: {
      containers: [
        {
          name: 'maf-obo'
          // azd replaces the placeholder on the first `azd deploy`; later provisions keep the deployed image.
          image: empty(mafOboImage) ? 'mcr.microsoft.com/azuredocs/containerapps-helloworld:latest' : mafOboImage
          resources: {
            cpu: json('0.5')
            memory: '1Gi'
          }
          env: map(items(settings), item => { name: item.key, value: item.value })
        }
      ]
      scale: {
        minReplicas: 1
        maxReplicas: 2
      }
    }
  }
}

resource bot 'Microsoft.BotService/botServices@2022-09-15' = {
  name: 'bot-${token}'
  location: 'global'
  tags: tags
  kind: 'azurebot'
  sku: { name: 'F0' }
  properties: {
    displayName: agentName
    endpoint: 'https://${app.properties.configuration.ingress.fqdn}/api/messages'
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

// "AAD v2 with Federated Credentials": the Bot Service token store signs in with a federated credential on the
// Bot app (subject .../<oauthUniqueId>), so the connection has no client secret.
resource sso 'Microsoft.BotService/botServices/connections@2022-09-15' = {
  parent: bot
  name: oauthConnectionName
  location: 'global'
  properties: {
    serviceProviderId: 'c00b44ab-5e16-c44c-af26-2fd5bc55eb18'
    serviceProviderDisplayName: 'AAD v2 with Federated Credentials'
    clientId: botAppId
    scopes: blueprintScope
    parameters: [
      { key: 'UniqueIdentifier', value: oauthUniqueId }
      { key: 'TokenExchangeUrl', value: 'api://botid-${botAppId}' }
      { key: 'TenantId', value: tenantId }
      { key: 'LoginUri', value: loginUri }
    ]
  }
}

output registryLoginServer string = registry.properties.loginServer
output openAiEndpoint string = openAiEndpoint
output foundryName string = foundry.name
output foundryProjectName string = project.name
output fqdn string = app.properties.configuration.ingress.fqdn
output botName string = bot.name
