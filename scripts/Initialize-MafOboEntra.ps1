<#
.SYNOPSIS
    Entra and Agent 365 setup for a MAF-OBO deployment (azd preprovision hook). Safe to rerun.

.DESCRIPTION
    Creates, for the current azd environment (reruns reuse what this environment already created):
      1. Resource group and user-assigned managed identity (the Container App's identity)
      2. Agent 365 Blueprint + Agent Identity  (CI=true a365 setup all --authmode obo, run in .azure/<env>/a365)
      3. Delegated grants directly on the Agent Identity (Graph User.Read + Purview, Work IQ servers, AI Gateway),
         then trims the Blueprint's own grants and inheritable permissions (OBO consent must live on the Agent Identity)
    Everything is created fresh: the resource group must be new (or created earlier by this azd environment).
      4. Blueprint federated credential trusting the managed identity (no secret at runtime)
      5. Bot app registration for Teams SSO: api://botid-<app>/access_as_user, Teams clients pre-authorized,
         consent to the Blueprint's access_agent_as_user, federated credentials for the managed identity and the
         Bot Service token store (no secrets)
      6. Azure tools (unless ENABLE_AZURE_TOOLS=false): AI Gateway managed identity, ARM MCP service principal, an
         exchange app the gateway uses to call ARM MCP as the user (federated credential, consent), and the Agent
         Identity's Data.All permission on Azure AI Gateway
    and writes the IDs to the azd environment for infra/main.bicep.

.PARAMETER AgentName
    Display name base; defaults to AGENT_NAME from the azd environment, then "MAF-OBO-<env>". Must be unique in the
    tenant: the Agent 365 CLI looks Blueprints up by display name.

.PARAMETER SkipTrimBlueprint
    Keep the grants and inheritable permissions that `a365 setup all` put on the Blueprint.

.EXAMPLE
    azd up                                              # runs this script first
    pwsh ./scripts/Initialize-MafOboEntra.ps1 -WhatIf   # show what would be created or changed
#>
[CmdletBinding(SupportsShouldProcess)]
param(
    [Parameter(Mandatory = $false)]
    [string]$AgentName,

    [Parameter(Mandatory = $false)]
    [switch]$SkipTrimBlueprint
)

$ErrorActionPreference = 'Stop'
$script:Cmdlet = $PSCmdlet
$ProjectRoot = Split-Path -Parent $PSScriptRoot
$NewId = '<new>'

# Well-known IDs (constant across tenants)
$MicrosoftGraphAppId = '00000003-0000-0000-c000-000000000000'
$AiGatewayAppId = '18550318-e177-4205-a743-6816d6fcdc3f'
$ArmMcpAppId = '22bfbae3-f4e7-485f-be43-8cee15065084'   # Microsoft-hosted ARM MCP server (mcp.management.azure.com)
$TeamsClientAppIds = @('1fec8e78-bce4-4aaf-ab1b-5451cc387264', '5e3ce6c0-2b1f-4285-8d4b-75ee78787346')
$BotTokenStoreAppSegment = '9ExAW52n_ky4ZiS_jhpJIQ'   # Bot Service token store app ID, base64url (FIC subject format)
$GraphScopes = 'User.Read ProtectionScopes.Compute.User Content.Process.User ContentActivity.Write'

. (Join-Path $PSScriptRoot 'MafObo.Common.ps1')

function Test-Change([string]$Target, [string]$Action) { $script:Cmdlet.ShouldProcess($Target, $Action) }

function Set-AzdValue([string]$Name, [string]$Value) {
    if ($WhatIfPreference) { Write-Info "azd env $Name = $Value"; return }
    Invoke-Native -Exe 'azd' -Arguments @('env', 'set', $Name, $Value) | Out-Null
}

function Confirm-ServicePrincipal([string]$AppId, [string]$Label) {
    $sp = Get-ServicePrincipal $AppId
    if ($sp) { return $sp.id }
    if (-not (Test-Change $Label "Create service principal for $AppId")) { return $NewId }
    $sp = Invoke-Az @('ad', 'sp', 'create', '--id', $AppId)
    Write-Ok "Created service principal: $Label"
    return $sp.id
}

function Set-DelegatedGrant([string]$ClientSpId, [string]$ResourceSpId, [string]$Scope, [string]$Label) {
    if ($ClientSpId -eq $NewId -or $ResourceSpId -eq $NewId) {
        Test-Change $Label "Grant '$Scope' (tenant-wide)" | Out-Null
        return
    }
    $filter = "clientId eq '$ClientSpId' and resourceId eq '$ResourceSpId' and consentType eq 'AllPrincipals'"
    $existing = (Invoke-Graph -Path "/v1.0/oauth2PermissionGrants?`$filter=$filter").value | Select-Object -First 1
    if ($existing -and $existing.scope.Trim() -eq $Scope) { Write-Info "$Label already granted"; return }
    if (-not (Test-Change $Label "Grant '$Scope' (tenant-wide)")) { return }
    if ($existing) {
        Invoke-Graph -Method PATCH -Path "/v1.0/oauth2PermissionGrants/$($existing.id)" -Body @{ scope = $Scope } | Out-Null
    }
    else {
        Invoke-Graph -Method POST -Path '/v1.0/oauth2PermissionGrants' -Body @{
            clientId = $ClientSpId; consentType = 'AllPrincipals'; resourceId = $ResourceSpId; scope = $Scope
        } | Out-Null
    }
    Write-Ok "Granted $Label"
}

function Set-FederatedCredential([string]$AppId, [string]$Name, [string]$Subject, [string]$Description, [string]$TenantId) {
    if ($AppId -eq $NewId -or $Subject -like "*$NewId*") { Test-Change $Name "Add federated credential ($Description)" | Out-Null; return }
    $existing = Invoke-Az @('ad', 'app', 'federated-credential', 'list', '--id', $AppId)
    if ($existing | Where-Object { $_.subject -eq $Subject }) { Write-Info "Federated credential present: $Description"; return }
    if (-not (Test-Change $Name "Add federated credential ($Description)")) { return }
    $file = [System.IO.Path]::GetTempFileName()
    @{
        name        = $Name
        issuer      = "https://login.microsoftonline.com/$TenantId/v2.0"
        subject     = $Subject
        audiences   = @('api://AzureADTokenExchange')
        description = $Description
    } | ConvertTo-Json | Set-Content -Path $file
    try { Invoke-Az @('ad', 'app', 'federated-credential', 'create', '--id', $AppId, '--parameters', "@$file") | Out-Null }
    finally { Remove-Item $file -Force }
    Write-Ok "Federated credential: $Description"
}

# --- 0. Context -----------------------------------------------------------------------------------------------
Write-Step '0. Context'
$azd = Get-AzdValues
$envName = $azd['AZURE_ENV_NAME']
$location = $azd['AZURE_LOCATION']
if (-not $envName -or -not $location -or -not $azd['AZURE_SUBSCRIPTION_ID']) {
    throw 'Run inside an azd environment with a subscription and location (azd env new <name>).'
}
Invoke-Native -Exe 'az' -Arguments @('account', 'set', '--subscription', $azd['AZURE_SUBSCRIPTION_ID']) | Out-Null
$tenantId = (Invoke-Az @('account', 'show')).tenantId
if (-not $AgentName) { $AgentName = if ($azd['AGENT_NAME']) { $azd['AGENT_NAME'] } else { "MAF-OBO-$envName" } }
if ($AgentName.Length -gt 20) { throw "AgentName '$AgentName' is longer than 20 characters (Blueprint, Bot and Teams names derive from it)." }
$safeEnv = ($envName.ToLower() -replace '[^a-z0-9-]', '-')
$resourceGroup = if ($azd['AZURE_RESOURCE_GROUP']) { $azd['AZURE_RESOURCE_GROUP'] } else { "rg-$safeEnv" }
$identityName = if ($azd['MANAGED_IDENTITY_NAME']) { $azd['MANAGED_IDENTITY_NAME'] } else { "id-$safeEnv" }
# Azure tools (ARM MCP + Microsoft Learn through a new Azure AI Gateway). ENABLE_AZURE_TOOLS=false skips them.
$azureTools = $azd['ENABLE_AZURE_TOOLS'] -ne 'false'
$gatewayIdentityName = "id-$safeEnv-aigw"
$a365Dir = Join-Path $ProjectRoot ".azure/$envName/a365"
Write-Info "Tenant $tenantId · subscription $($azd['AZURE_SUBSCRIPTION_ID']) · $location"
Write-Info "Agent '$AgentName' · resource group $resourceGroup · identity $identityName"


# --- 1. Prerequisites (read-only) ---------------------------------------------------------------------------
Write-Step '1. Prerequisites'
$env:CI = 'true'   # Agent 365 CLI: skip the startup update check against nuget.org
# a365 setup all (next step) runs the CLI's own requirements check, so skip the preflight's copy (one sign-in fewer).
& (Join-Path $PSScriptRoot 'Test-MafOboPrerequisites.ps1') -SkipA365Requirements
if ($LASTEXITCODE -ne 0) { throw 'Prerequisite checks failed (see above); nothing was created.' }

# --- 2. Blueprint and Agent Identity (first: fails before anything is created in Azure) --------------------------------------------------------------
Write-Step '2. Agent 365 Blueprint and Agent Identity'
$generatedPath = Join-Path $a365Dir 'a365.generated.config.json'
$generated = if (Test-Path $generatedPath) { Get-Content -Raw $generatedPath | ConvertFrom-Json } else { $null }
if (-not $generated.agenticAppId) {
    if (Test-Change "$AgentName Blueprint" 'a365 setup all --authmode obo (Blueprint, Agent Identity, registration)') {
        New-Item -ItemType Directory -Force -Path $a365Dir | Out-Null
        Copy-Item (Join-Path $ProjectRoot 'ToolingManifest.json') $a365Dir -Force
        Push-Location $a365Dir
        # The CLI prints the new Blueprint client secret; mask it (device codes and prompts still show).
        try { & a365 setup all --agent-name $AgentName --authmode obo --tenant-id $tenantId 2>&1 | ForEach-Object { "$_" -replace '(?i)(client secret:\s*)\S+', '$1[hidden]' } | Out-Host }
        finally { Pop-Location }
        if (-not (Test-Path $generatedPath)) { throw "a365 setup all did not write $generatedPath; see its output above." }
        $generated = Get-Content -Raw $generatedPath | ConvertFrom-Json
        if (-not $generated.agenticAppId) { throw 'a365 setup all did not create the Agent Identity (agenticAppId missing); rerun after fixing its errors.' }
        Write-Ok "Blueprint $($generated.agentBlueprintId), Agent Identity $($generated.agenticAppId)"
    }
}
else { Write-Info "Blueprint $($generated.agentBlueprintId) and Agent Identity $($generated.agenticAppId) exist" }
$blueprintAppId = if ($generated.agentBlueprintId) { $generated.agentBlueprintId } else { $NewId }

# The agent authenticates as the Blueprint with the managed identity's federated credential (step 5), so the client
# secret the CLI creates is never used: remove it from the Blueprint and from the CLI's generated config.
if ($blueprintAppId -ne $NewId) {
    foreach ($secret in @(Invoke-Az @('ad', 'app', 'credential', 'list', '--id', $blueprintAppId))) {
        if (Test-Change "Blueprint secret $($secret.displayName)" 'Remove (unused; the agent uses a federated credential)') {
            Invoke-Native -Exe 'az' -Arguments @('ad', 'app', 'credential', 'delete', '--id', $blueprintAppId, '--key-id', $secret.keyId) | Out-Null
            Write-Ok "Removed Blueprint client secret '$($secret.displayName)'"
        }
    }
    if ($generated.agentBlueprintClientSecret -and -not $WhatIfPreference) {
        $generated.agentBlueprintClientSecret = ''
        $generated | ConvertTo-Json -Depth 20 | Set-Content -Path $generatedPath
    }
}
$blueprintObjectId = if ($generated.agentBlueprintObjectId) { $generated.agentBlueprintObjectId } else { $NewId }
$agentIdentityAppId = if ($generated.agenticAppId) { $generated.agenticAppId } else { $NewId }

# --- 3. Resource group and managed identity ------------------------------------------------------------------
Write-Step '3. Resource providers, resource group and managed identity'
foreach ($provider in 'Microsoft.ApiManagement', 'Microsoft.App', 'Microsoft.BotService', 'Microsoft.ContainerRegistry', 'Microsoft.CognitiveServices', 'Microsoft.OperationalInsights', 'Microsoft.ManagedIdentity') {
    $state = Invoke-Native -Exe 'az' -Arguments @('provider', 'show', '-n', $provider, '--query', 'registrationState', '-o', 'tsv')
    if ($state -eq 'Registered') { continue }
    if (Test-Change $provider 'Register resource provider') {
        Invoke-Native -Exe 'az' -Arguments @('provider', 'register', '-n', $provider, '--wait') | Out-Null
        Write-Ok "Registered $provider"
    }
}
# Fresh resource group only: `azd down` deletes the whole group, so never adopt one this environment didn't create.
$existingGroup = Invoke-Az @('group', 'show', '-n', $resourceGroup) -AllowFailure
if ($existingGroup -and $existingGroup.tags.'azd-env-name' -ne $envName) {
    throw "Resource group $resourceGroup already exists and wasn't created by azd environment '$envName'. Choose another AZURE_RESOURCE_GROUP or environment name."
}
if (Test-Change $resourceGroup 'Create or update resource group') {
    Invoke-Az @('group', 'create', '-n', $resourceGroup, '-l', $location, '--tags', "azd-env-name=$envName") | Out-Null
    Write-Ok "Resource group $resourceGroup"
}
$identity = Invoke-Az @('identity', 'show', '-n', $identityName, '-g', $resourceGroup) -AllowFailure
if (-not $identity -and (Test-Change $identityName 'Create user-assigned managed identity')) {
    $identity = Invoke-Az @('identity', 'create', '-n', $identityName, '-g', $resourceGroup, '-l', $location)
    Write-Ok "Managed identity $identityName"
}
elseif ($identity) { Write-Info "Managed identity $identityName exists" }
$gatewayIdentity = $null
if ($azureTools) {
    # The AI Gateway uses this identity to exchange the user's token for an ARM MCP token (no secret).
    $gatewayIdentity = Invoke-Az @('identity', 'show', '-n', $gatewayIdentityName, '-g', $resourceGroup) -AllowFailure
    if (-not $gatewayIdentity -and (Test-Change $gatewayIdentityName 'Create user-assigned managed identity for the AI Gateway')) {
        $gatewayIdentity = Invoke-Az @('identity', 'create', '-n', $gatewayIdentityName, '-g', $resourceGroup, '-l', $location)
        Write-Ok "Managed identity $gatewayIdentityName (AI Gateway token exchange)"
    }
    elseif ($gatewayIdentity) { Write-Info "Managed identity $gatewayIdentityName exists" }
}
$identityPrincipalId = if ($identity) { $identity.principalId } else { $NewId }

# --- 4. Delegated grants on the Agent Identity ---------------------------------------------------------------
Write-Step '4. Permissions on the Agent Identity'
$agentIdentitySpId = if ($agentIdentityAppId -ne $NewId) { (Get-ServicePrincipal $agentIdentityAppId).id } else { $NewId }
if (-not $agentIdentitySpId) { throw "Agent Identity service principal $agentIdentityAppId not found." }

$grants = [ordered]@{ $MicrosoftGraphAppId = @{ Scope = $GraphScopes; Label = 'Microsoft Graph (profile + Purview)' } }
foreach ($server in Get-WorkIqServers $azd $ProjectRoot) {
    $grants[$server.audience] = @{ Scope = $server.scope; Label = "Work IQ $($server.mcpServerName)" }
}
if ($azureTools) {
    $grants[$AiGatewayAppId] = @{ Scope = 'Data.All'; Label = 'Azure AI Gateway' }
}
foreach ($resourceAppId in $grants.Keys) {
    $grant = $grants[$resourceAppId]
    $resourceSpId = Confirm-ServicePrincipal $resourceAppId $grant.Label
    Set-DelegatedGrant $agentIdentitySpId $resourceSpId $grant.Scope "$($grant.Label): $($grant.Scope)"
}

if (-not $SkipTrimBlueprint -and $blueprintAppId -ne $NewId) {
    $blueprintSp = Get-ServicePrincipal $blueprintAppId
    foreach ($grant in (Invoke-Graph -Path "/v1.0/servicePrincipals/$($blueprintSp.id)/oauth2PermissionGrants").value) {
        if (Test-Change "Blueprint grant $($grant.scope)" 'Remove (OBO consent lives on the Agent Identity)') {
            Invoke-Graph -Method DELETE -Path "/v1.0/oauth2PermissionGrants/$($grant.id)" | Out-Null
            Write-Ok "Removed Blueprint grant: $($grant.scope)"
        }
    }
    $inheritablePath = "/beta/applications/$blueprintObjectId/microsoft.graph.agentIdentityBlueprint/inheritablePermissions"
    foreach ($permission in (Invoke-Graph -Path $inheritablePath).value) {
        if (Test-Change "Blueprint inheritable permission $($permission.resourceAppId)" 'Remove') {
            Invoke-Graph -Method DELETE -Path "$inheritablePath/$($permission.resourceAppId)" | Out-Null
            Write-Ok "Removed inheritable permission for $($permission.resourceAppId)"
        }
    }
}

# --- 5. Blueprint federated credential -----------------------------------------------------------------------
Write-Step '5. Blueprint trusts the managed identity'
Set-FederatedCredential $blueprintAppId "fic-$identityName" $identityPrincipalId "Container App managed identity $identityName -> Blueprint" $tenantId

# --- 6. Bot app registration (Teams SSO) ---------------------------------------------------------------------
Write-Step '6. Bot app registration'
$botDisplayName = "$AgentName Bot"
$bot = (Invoke-Az @('ad', 'app', 'list', '--display-name', $botDisplayName)) | Select-Object -First 1
if (-not $bot -and (Test-Change $botDisplayName 'Create single-tenant app registration')) {
    $bot = Invoke-Az @('ad', 'app', 'create', '--display-name', $botDisplayName, '--sign-in-audience', 'AzureADMyOrg',
        '--web-redirect-uris', 'https://token.botframework.com/.auth/web/redirect')
    Write-Ok "Bot app $($bot.appId)"
}
elseif ($bot) { Write-Info "Bot app $($bot.appId) exists" }
$botAppId = if ($bot) { $bot.appId } else { $NewId }
$botSpId = if ($bot) { Confirm-ServicePrincipal $botAppId $botDisplayName } else { $NewId }

if ($bot) {
    $scopeId = ($bot.api.oauth2PermissionScopes | Where-Object { $_.value -eq 'access_as_user' }).id
    if (-not $scopeId) { $scopeId = [guid]::NewGuid().ToString() }
    $scope = @{
        id = $scopeId; value = 'access_as_user'; type = 'User'; isEnabled = $true
        adminConsentDisplayName = "Access $AgentName as the signed-in user"
        adminConsentDescription = "Lets Teams sign the user in to $AgentName (SSO)."
        userConsentDisplayName = "Access $AgentName as you"
        userConsentDescription = "Lets Teams sign you in to $AgentName."
    }
    $blueprintScopeId = if ($blueprintAppId -ne $NewId) {
        Invoke-Native -Exe 'az' -Arguments @('ad', 'app', 'show', '--id', $blueprintAppId, '--query',
            "api.oauth2PermissionScopes[?value=='access_agent_as_user'].id | [0]", '-o', 'tsv')
    }
    if (Test-Change $botDisplayName 'Expose api://botid-<app>/access_as_user, pre-authorize Teams, require Blueprint access_agent_as_user') {
        # Scope first; Graph rejects pre-authorizing a scope that doesn't exist yet.
        Invoke-Graph -Method PATCH -Path "/v1.0/applications/$($bot.id)" -Body @{
            identifierUris = @("api://botid-$botAppId")
            api            = @{ requestedAccessTokenVersion = 2; oauth2PermissionScopes = @($scope) }
        } | Out-Null
        $body = @{
            api = @{
                requestedAccessTokenVersion = 2
                oauth2PermissionScopes      = @($scope)
                preAuthorizedApplications   = @($TeamsClientAppIds | ForEach-Object { @{ appId = $_; delegatedPermissionIds = @($scopeId) } })
            }
        }
        if ($blueprintScopeId) {
            $body.requiredResourceAccess = @(@{ resourceAppId = $blueprintAppId; resourceAccess = @(@{ id = $blueprintScopeId; type = 'Scope' }) })
        }
        Invoke-Graph -Method PATCH -Path "/v1.0/applications/$($bot.id)" -Body $body | Out-Null
        Write-Ok 'SSO scope, Teams pre-authorization and Blueprint permission set'
    }
}
$blueprintSpId = if ($blueprintAppId -ne $NewId) { (Get-ServicePrincipal $blueprintAppId).id } else { $NewId }
Set-DelegatedGrant $botSpId $blueprintSpId 'access_agent_as_user' 'Bot app -> Blueprint access_agent_as_user'

$oauthUniqueId = if ($azd['OAUTH_UNIQUE_ID']) { $azd['OAUTH_UNIQUE_ID'] } else { "$safeEnv-oauth" }
$tenantSegment = [Convert]::ToBase64String(([guid]$tenantId).ToByteArray()).TrimEnd('=').Replace('+', '-').Replace('/', '_')
Set-FederatedCredential $botAppId "fic-$identityName" $identityPrincipalId "Container App managed identity $identityName -> Bot app (channel auth)" $tenantId
Set-FederatedCredential $botAppId "fic-$safeEnv-tokenstore" "/eid1/c/pub/t/$tenantSegment/a/$BotTokenStoreAppSegment/$oauthUniqueId" "Azure Bot OAuth connection (token store)" $tenantId

# --- 6b. ARM MCP exchange app (Azure tools) -------------------------------------------------------------------
$exchangeAppId = ''
if ($azureTools) {
    Write-Step '6b. Azure tools: ARM MCP exchange app'
    # The gateway signs in as this app (federated credential from its managed identity) to exchange the user's token
    # for one the ARM MCP server accepts: calls run as the user, with the user's Azure RBAC.
    $armMcpSpId = Confirm-ServicePrincipal $ArmMcpAppId 'ARM MCP server'
    $exchangeName = "$AgentName ARM exchange"
    $exchange = (Invoke-Az @('ad', 'app', 'list', '--display-name', $exchangeName)) | Select-Object -First 1
    if (-not $exchange -and (Test-Change $exchangeName 'Create single-tenant app registration')) {
        $exchange = Invoke-Az @('ad', 'app', 'create', '--display-name', $exchangeName, '--sign-in-audience', 'AzureADMyOrg')
        Write-Ok "Exchange app $($exchange.appId)"
    }
    elseif ($exchange) { Write-Info "Exchange app $($exchange.appId) exists" }
    if ($exchange) {
        $exchangeAppId = $exchange.appId
        $exchangeSpId = Confirm-ServicePrincipal $exchangeAppId $exchangeName
        $scopeId = ($exchange.api.oauth2PermissionScopes | Where-Object { $_.value -eq 'FederationApp.Access' }).id
        if (-not $scopeId) { $scopeId = [guid]::NewGuid().ToString() }
        $scope = @{
            id = $scopeId; value = 'FederationApp.Access'; type = 'Admin'; isEnabled = $true
            adminConsentDisplayName = 'Azure AI Gateway token exchange'
            adminConsentDescription = "Lets Azure AI Gateway exchange a user's token to call ARM MCP for $AgentName."
        }
        $mcpAccessId = if ($armMcpSpId -ne $NewId) {
            Invoke-Native -Exe 'az' -Arguments @('ad', 'sp', 'show', '--id', $ArmMcpAppId, '--query', "oauth2PermissionScopes[?value=='MCP.Access'].id | [0]", '-o', 'tsv')
        }
        if (Test-Change $exchangeName 'Expose FederationApp.Access, pre-authorize Azure AI Gateway, require ARM MCP MCP.Access') {
            Invoke-Graph -Method PATCH -Path "/v1.0/applications/$($exchange.id)" -Body @{
                identifierUris = @("api://$exchangeAppId")
                api            = @{ requestedAccessTokenVersion = 2; oauth2PermissionScopes = @($scope) }
            } | Out-Null
            $body = @{
                api = @{
                    requestedAccessTokenVersion = 2
                    oauth2PermissionScopes      = @($scope)
                    preAuthorizedApplications   = @(@{ appId = $AiGatewayAppId; delegatedPermissionIds = @($scopeId) })
                }
            }
            if ($mcpAccessId) { $body.requiredResourceAccess = @(@{ resourceAppId = $ArmMcpAppId; resourceAccess = @(@{ id = $mcpAccessId; type = 'Scope' }) }) }
            Invoke-Graph -Method PATCH -Path "/v1.0/applications/$($exchange.id)" -Body $body | Out-Null
            Write-Ok 'Exchange scope, AI Gateway pre-authorization and ARM MCP permission set'
        }
        Set-DelegatedGrant $exchangeSpId $armMcpSpId 'MCP.Access' 'Exchange app -> ARM MCP MCP.Access'
        $gatewayPrincipalId = if ($gatewayIdentity) { $gatewayIdentity.principalId } else { $NewId }
        Set-FederatedCredential $exchangeAppId "fic-$gatewayIdentityName" $gatewayPrincipalId "AI Gateway managed identity $gatewayIdentityName -> exchange app" $tenantId
    }
}

# --- 7. Values for Bicep and the Teams package ---------------------------------------------------------------
Write-Step '7. azd environment'
Set-AzdValue 'AZURE_TENANT_ID' $tenantId
Set-AzdValue 'AZURE_RESOURCE_GROUP' $resourceGroup
Set-AzdValue 'AGENT_NAME' $AgentName
Set-AzdValue 'MANAGED_IDENTITY_NAME' $identityName
Set-AzdValue 'MANAGED_IDENTITY_PRINCIPAL_ID' $identityPrincipalId
Set-AzdValue 'MANAGED_IDENTITY_CLIENT_ID' $(if ($identity) { $identity.clientId } else { $NewId })
Set-AzdValue 'BLUEPRINT_APP_ID' $blueprintAppId
Set-AzdValue 'AGENT_IDENTITY_APP_ID' $agentIdentityAppId
Set-AzdValue 'BOT_APP_ID' $botAppId
Set-AzdValue 'OAUTH_UNIQUE_ID' $oauthUniqueId
Set-AzdValue 'ENABLE_AZURE_TOOLS' $(if ($azureTools) { 'true' } else { 'false' })
Set-AzdValue 'AIGW_IDENTITY_NAME' $(if ($azureTools) { $gatewayIdentityName } else { '' })
Set-AzdValue 'AIGW_IDENTITY_CLIENT_ID' $(if ($gatewayIdentity) { $gatewayIdentity.clientId } elseif ($azureTools) { $NewId } else { '' })
Set-AzdValue 'ARM_EXCHANGE_APP_ID' $(if ($exchangeAppId) { $exchangeAppId } elseif ($azureTools) { $NewId } else { '' })
# The person running setup can use the Azure tools straight away; add others with AI_GATEWAY_TOOL_USERS.
Set-AzdValue 'DEPLOYER_PRINCIPAL_ID' (Invoke-Native -Exe 'az' -Arguments @('ad', 'signed-in-user', 'show', '--query', 'id', '-o', 'tsv'))
if (-not $azd['TEAMS_APP_ID']) { Set-AzdValue 'TEAMS_APP_ID' ([guid]::NewGuid().ToString()) }
if (-not $azd['PIP_INDEX_URL']) { Set-AzdValue 'PIP_INDEX_URL' 'https://pypi.org/simple/' }
Write-Ok 'Entra and Agent 365 setup complete'
