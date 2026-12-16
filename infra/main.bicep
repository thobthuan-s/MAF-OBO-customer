// MAF-OBO: Azure side of a deployment (see README "Deploy to another tenant"). Everything is created fresh in a new
// resource group; nothing existing is reused. Includes an Azure AI Gateway for the Azure (ARM MCP) and Learn tools.
// Entra objects (Blueprint, Agent Identity, Bot app) and the managed identity are created first by
// scripts/Initialize-MafOboEntra.ps1 (azd preprovision hook); their IDs arrive here as parameters.
targetScope = 'subscription'

@minLength(1)
@maxLength(48)
@description('azd environment name; used in resource names.')
param environmentName string

@description('Region for the agent resources.')
param location string

param resourceGroupName string
param agentName string
param tenantId string
param managedIdentityName string
param managedIdentityPrincipalId string
param managedIdentityClientId string
param blueprintAppId string
param agentIdentityAppId string
param botAppId string
@description('Must match the Bot app federated credential subject written by the preprovision script.')
param oauthUniqueId string
param oauthConnectionName string = 'AgentSso'

@description('Region for the Microsoft Foundry resource (model availability and quota differ by region).')
param foundryLocation string = 'eastus2'
param modelName string = 'gpt-5.6-terra'
param modelVersion string = '2026-07-09'
@description('Thousands of tokens per minute (GlobalStandard).')
param modelCapacity int = 100
param reasoningEffort string = 'medium'

@description('Create an Azure AI Gateway with ARM MCP (as the user) and Microsoft Learn tool servers.')
param enableAzureTools bool = true
param aiGatewayIdentityName string = ''
param aiGatewayIdentityClientId string = ''
param armExchangeAppId string = ''
@description('Signed-in user running the setup; gets "AI Gateway Tools User" on the tool servers.')
param deployerPrincipalId string = ''
@description('Extra users or groups (comma-separated object IDs) for "AI Gateway Tools User".')
param aiGatewayToolUsers string = ''
param enableToolThreatProtection bool = true
param workiqServers string = 'mcp_MailTools,mcp_SharePointRemoteServer,mcp_Admin365_GraphTools'
param mcpWriteTools string = ''
@description('Write tools exposed only behind a human approval card. Default: SharePoint/OneDrive createSmallTextFile; "none" turns the write off.')
param mcpApprovalTools string = 'createSmallTextFile'
param otelSensitiveData bool = true

@description('Image deployed by azd (SERVICE_MAF_OBO_IMAGE_NAME); empty on the first provision.')
param mafOboImage string = ''

var tags = { 'azd-env-name': environmentName, agent: agentName }

// Placeholders in main.parameters.json are replaced by scripts/Initialize-MafOboEntra.ps1 (preprovision hook).
var preprovisionValues = [resourceGroupName, tenantId, managedIdentityName, managedIdentityPrincipalId, managedIdentityClientId, blueprintAppId, agentIdentityAppId, botAppId, oauthUniqueId, agentName]
var missingPreprovision = filter(preprovisionValues, v => v == 'set-by-preprovision')

resource rg 'Microsoft.Resources/resourceGroups@2024-03-01' = {
  name: empty(missingPreprovision) ? resourceGroupName : fail('Run scripts/Initialize-MafOboEntra.ps1 first (azd preprovision hook): Entra values are missing.')
  location: location
  tags: tags
}

var toolUsers = filter(union(empty(deployerPrincipalId) ? [] : [deployerPrincipalId], map(split(aiGatewayToolUsers, ','), id => trim(id))), id => !empty(id))

module aiGateway 'aigateway.bicep' = if (enableAzureTools) {
  scope: rg
  params: {
    location: location
    tags: tags
    token: toLower(uniqueString(subscription().id, rg.id, environmentName))
    gatewayIdentityName: aiGatewayIdentityName
    gatewayIdentityClientId: aiGatewayIdentityClientId
    armExchangeAppId: armExchangeAppId
    toolUserPrincipalIds: toolUsers
    enableToolThreatProtection: enableToolThreatProtection
  }
}

module app 'resources.bicep' = {
  scope: rg
  params: {
    environmentName: environmentName
    location: location
    tags: tags
    agentName: agentName
    tenantId: tenantId
    managedIdentityName: managedIdentityName
    managedIdentityPrincipalId: managedIdentityPrincipalId
    managedIdentityClientId: managedIdentityClientId
    blueprintAppId: blueprintAppId
    agentIdentityAppId: agentIdentityAppId
    botAppId: botAppId
    oauthUniqueId: oauthUniqueId
    oauthConnectionName: oauthConnectionName
    foundryLocation: foundryLocation
    modelName: modelName
    modelVersion: modelVersion
    modelCapacity: modelCapacity
    reasoningEffort: reasoningEffort
    aiGatewayLearnMcpUrl: enableAzureTools ? aiGateway!.outputs.learnMcpUrl : ''
    aiGatewayArmMcpUrl: enableAzureTools ? aiGateway!.outputs.armMcpUrl : ''
    workiqServers: workiqServers
    mcpWriteTools: mcpWriteTools
    mcpApprovalTools: mcpApprovalTools
    otelSensitiveData: otelSensitiveData
    mafOboImage: mafOboImage
  }
}

output AZURE_RESOURCE_GROUP string = rg.name
output AZURE_CONTAINER_REGISTRY_ENDPOINT string = app.outputs.registryLoginServer
output AZURE_OPENAI_ENDPOINT string = app.outputs.openAiEndpoint
output FOUNDRY_NAME string = app.outputs.foundryName
output FOUNDRY_PROJECT_NAME string = app.outputs.foundryProjectName
output BOT_DOMAIN string = app.outputs.fqdn
output BOT_NAME string = app.outputs.botName
output OAUTH_CONNECTION_NAME string = oauthConnectionName
output AI_GATEWAY_NAME string = enableAzureTools ? aiGateway!.outputs.name : ''
output AI_GATEWAY_ARM_MCP_URL string = enableAzureTools ? aiGateway!.outputs.armMcpUrl : ''
output AI_GATEWAY_LEARN_MCP_URL string = enableAzureTools ? aiGateway!.outputs.learnMcpUrl : ''
