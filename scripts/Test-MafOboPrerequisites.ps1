<#
.SYNOPSIS
    Preflight for a MAF-OBO deployment: lists every prerequisite as PASS / WARN / FAIL.

.DESCRIPTION
    Checks the signed-in Azure CLI account and target tenant/subscription before `azd up` creates anything:
    tools and PowerShell modules, Entra roles, Azure roles, licences, the Agent 365 CLI requirements, Blueprint name collisions, the
    service principals and resource providers the deployment needs, that the resource group is new, and the
    Microsoft Foundry model's availability and quota. Uses the current azd environment's values when there is one.
    Exits 1 when a check fails. Runs automatically at the start of the azd preprovision hook.

    Missing local tools (az, azd, .NET 8, Agent 365 CLI) and PowerShell modules are listed with their install
    command first. In an interactive terminal it asks before installing them; -Install installs without asking.
    Everything else is read-only.

.PARAMETER SkipA365Requirements
    Don't run `a365 setup requirements` (it may open a browser sign-in for a new tenant).

.PARAMETER Install
    Install missing tools and PowerShell modules without asking (winget on Windows, Homebrew or Microsoft's install
    scripts on macOS/Linux, Install-Module -Scope CurrentUser for modules).

.PARAMETER ToolsOnly
    Install (or list) missing tools and check them, then stop: no sign-in, tenant or Azure checks. Run this first on a
    fresh machine, before az login, then run the full check after signing in.

.EXAMPLE
    pwsh ./scripts/Test-MafOboPrerequisites.ps1 -ToolsOnly -Install   # fresh machine, before signing in
    pwsh ./scripts/Test-MafOboPrerequisites.ps1                       # after az login, azd auth login, azd env new
#>
[CmdletBinding()]
param(
    [Parameter(Mandatory = $false)]
    [switch]$SkipA365Requirements,

    [Parameter(Mandatory = $false)]
    [switch]$Install,

    [Parameter(Mandatory = $false)]
    [switch]$ToolsOnly
)

$ErrorActionPreference = 'Stop'
$WhatIfPreference = $false   # read-only checks; ignore -WhatIf from the calling script
$ProjectRoot = Split-Path -Parent $PSScriptRoot
. (Join-Path $PSScriptRoot 'MafObo.Common.ps1')

$results = [System.Collections.Generic.List[object]]::new()
function Add-Result([string]$Area, [string]$Status, [string]$Detail) {
    $results.Add([pscustomobject]@{ Area = $Area; Status = $Status; Detail = $Detail })
    switch ($Status) { 'PASS' { Write-Ok "$Area — $Detail" } 'WARN' { Write-Warn "$Area — $Detail" } 'FAIL' { Write-Fail "$Area — $Detail" } default { Write-Info "$Area — $Detail" } }
}

$Roles = @{
    GlobalAdministrator         = '62e90394-69f5-4237-9190-012177145e10'
    PrivilegedRoleAdministrator = 'e8611ab8-c189-46e8-94e1-60213ab1f814'
    CloudApplicationAdministrator = '158c047a-c907-4556-b7ef-446551a6b5f7'
    ApplicationAdministrator    = '9b895d92-2cd3-44c7-9d02-a6ac2d5ea5c3'
    AgentIdAdministrator        = 'db506228-d27e-4b7d-95e5-295956d6615f'
    AgentIdDeveloper            = 'adb2368d-a9be-41b5-8667-d96778e081b0'
}

# --- Missing tools: offer to install (the only part that changes the machine) -----------------------------------------
$A365CliVersion = '2.0.4'
$HomeDotnet = Join-Path $HOME '.dotnet'

function Update-SessionPath {
    # Make tools installed just now visible to this session (and to azd's later steps in the same process).
    if ($IsWindows) {
        $env:Path = [Environment]::GetEnvironmentVariable('Path', 'Machine') + ';' + [Environment]::GetEnvironmentVariable('Path', 'User')
    }
    foreach ($dir in $HomeDotnet, (Join-Path $HomeDotnet 'tools')) {
        if ((Test-Path $dir) -and ($env:PATH -split [IO.Path]::PathSeparator) -notcontains $dir) {
            $env:PATH = $env:PATH + [IO.Path]::PathSeparator + $dir
        }
    }
    if (-not $IsWindows -and -not $env:DOTNET_ROOT -and (Test-Path (Join-Path $HomeDotnet 'dotnet'))) { $env:DOTNET_ROOT = $HomeDotnet }
}

function Invoke-Installer([string]$Exe, [string[]]$Arguments) {
    & $Exe @Arguments | Out-Host
    if ($LASTEXITCODE -ne 0) { throw "$Exe $($Arguments -join ' ') exited with $LASTEXITCODE" }
}

function Test-A365Runs {
    if (-not (Get-Command a365 -ErrorAction SilentlyContinue)) { return $false }
    $env:CI = 'true'   # a365: skip the startup update check against nuget.org
    return [string](Invoke-Native -Exe 'a365' -Arguments @('--version') -AllowFailure) -match '^\d+\.\d+'
}

function Test-DotNet8 {
    if (-not (Get-Command dotnet -ErrorAction SilentlyContinue)) { return $false }
    return [string](Invoke-Native -Exe 'dotnet' -Arguments @('--list-runtimes') -AllowFailure) -match 'Microsoft\.NETCore\.App 8\.'
}

Update-SessionPath
$hasWinget = [bool](Get-Command winget -ErrorAction SilentlyContinue)
$hasBrew = [bool](Get-Command brew -ErrorAction SilentlyContinue)
$plan = [System.Collections.Generic.List[object]]::new()
function Add-Plan([string]$Name, [string]$Command, [scriptblock]$Run) {
    $plan.Add([pscustomobject]@{ Name = $Name; Command = $Command; Run = $Run })
}

if (-not (Get-Command az -ErrorAction SilentlyContinue)) {
    if ($IsWindows -and $hasWinget) { Add-Plan 'Azure CLI' 'winget install -e --id Microsoft.AzureCLI' { Invoke-Installer 'winget' @('install', '-e', '--id', 'Microsoft.AzureCLI', '--accept-source-agreements', '--accept-package-agreements') } }
    elseif ($IsMacOS -and $hasBrew) { Add-Plan 'Azure CLI' 'brew install azure-cli' { Invoke-Installer 'brew' @('install', 'azure-cli') } }
    else { Add-Plan 'Azure CLI' 'see https://learn.microsoft.com/cli/azure/install-azure-cli' $null }
}
if (-not (Get-Command azd -ErrorAction SilentlyContinue)) {
    if ($IsWindows -and $hasWinget) { Add-Plan 'Azure Developer CLI' 'winget install -e --id Microsoft.Azd' { Invoke-Installer 'winget' @('install', '-e', '--id', 'Microsoft.Azd', '--accept-source-agreements', '--accept-package-agreements') } }
    elseif ($IsMacOS -and $hasBrew) { Add-Plan 'Azure Developer CLI' 'brew tap azure/azd && brew install azd' { Invoke-Installer 'brew' @('tap', 'azure/azd'); Invoke-Installer 'brew' @('install', 'azd') } }
    elseif (-not $IsWindows) { Add-Plan 'Azure Developer CLI' 'curl -fsSL https://aka.ms/install-azd.sh | bash' { Invoke-Installer 'bash' @('-c', 'curl -fsSL https://aka.ms/install-azd.sh | bash') } }
    else { Add-Plan 'Azure Developer CLI' 'see https://aka.ms/azd-install' $null }
}
$a365Present = [bool](Get-Command a365 -ErrorAction SilentlyContinue)
if (-not (Test-A365Runs)) {
    # The Agent 365 CLI is a .NET 8 tool: installing and running it both need .NET 8.
    if (-not (Test-DotNet8)) {
        if ($IsWindows -and $hasWinget) { Add-Plan '.NET 8 SDK' 'winget install -e --id Microsoft.DotNet.SDK.8' { Invoke-Installer 'winget' @('install', '-e', '--id', 'Microsoft.DotNet.SDK.8', '--accept-source-agreements', '--accept-package-agreements') } }
        elseif (-not $IsWindows) {
            Add-Plan '.NET 8 SDK' 'curl -sSL https://dot.net/v1/dotnet-install.sh | bash -s -- --channel 8.0   (installs to ~/.dotnet, no admin)' {
                Invoke-Installer 'bash' @('-c', 'curl -sSL https://dot.net/v1/dotnet-install.sh | bash -s -- --channel 8.0')
                Write-Info "Add to your shell profile for new terminals: export DOTNET_ROOT=`"$HomeDotnet`" PATH=`"`$PATH:${HomeDotnet}:${HomeDotnet}/tools`""
            }
        }
        else { Add-Plan '.NET 8 SDK' 'see https://dotnet.microsoft.com/download/dotnet/8.0' $null }
    }
    if (-not $a365Present) {
        Add-Plan "Agent 365 CLI $A365CliVersion" "dotnet tool install -g Microsoft.Agents.A365.DevTools.Cli --version $A365CliVersion" {
            Invoke-Installer 'dotnet' @('tool', 'install', '-g', 'Microsoft.Agents.A365.DevTools.Cli', '--version', $A365CliVersion)
        }
    }
}
foreach ($module in 'Microsoft.Graph.Authentication', 'Microsoft.Graph.Applications', 'ExchangeOnlineManagement') {
    if (-not (Get-Module -ListAvailable -Name $module)) {
        $m = $module
        # No -Repository: use whatever the machine has registered (PSGallery, or an internal mirror on managed devices).
        Add-Plan "PowerShell module $m" "Install-Module $m -Scope CurrentUser" { Install-Module -Name $m -Scope CurrentUser -Force -AllowClobber -ErrorAction Stop }.GetNewClosure()
    }
}

if ($plan.Count) {
    Write-Step 'Missing on this machine'
    foreach ($item in $plan) { Write-Warn "$($item.Name): $($item.Command)" }
    $installable = @($plan | Where-Object Run)
    $doInstall = $false
    if ($installable.Count -and $Install) { $doInstall = $true }
    elseif ($installable.Count -and -not [Console]::IsInputRedirected) {
        $answer = Read-Host "  Install the $($installable.Count) item(s) with a command above now? [Y/n]"
        $doInstall = $answer -notmatch '^\s*(n|no)\s*$'
    }
    if ($doInstall) {
        foreach ($item in $installable) {
            Write-Info "Installing $($item.Name)..."
            try { & $item.Run; Update-SessionPath; Write-Ok "$($item.Name) installed" }
            catch { Write-Fail "$($item.Name) not installed: $($_.Exception.Message)" }
        }
    }
    else { Write-Info 'Nothing installed. Install the items above (or rerun with -Install), then run this check again.' }
}

# --- Tools ---------------------------------------------------------------------------------------------------
Write-Step 'Tools'
Add-Result 'PowerShell' ($(if ($PSVersionTable.PSVersion -ge [version]'7.2') { 'PASS' } else { 'FAIL' })) "$($PSVersionTable.PSVersion) (7.2+ required)"
foreach ($tool in 'az', 'azd', 'a365') {
    if (-not (Get-Command $tool -ErrorAction SilentlyContinue)) { Add-Result $tool 'FAIL' 'not installed'; continue }
    $env:CI = 'true'   # a365: skip the startup update check against nuget.org
    $versionArgs = if ($tool -eq 'azd') { @('version') } else { @('--version') }
    $version = (Invoke-Native -Exe $tool -Arguments $versionArgs -AllowFailure) -split "`n" | Where-Object { $_.Trim() } | Select-Object -First 1
    if ($tool -eq 'a365') {
        if ([string]$version -notmatch '^\d+\.\d+') {
            Add-Result 'Agent 365 CLI' 'FAIL' "installed but 'a365 --version' fails; it needs the .NET 8 runtime (check: dotnet --list-runtimes)"
            continue
        }
        $ok = $version -match '^2\.'
        Add-Result 'Agent 365 CLI' ($(if ($ok) { 'PASS' } else { 'WARN' })) "$version (validated with 2.0.4; 3.x is preview)"
    }
    else { Add-Result $tool 'PASS' $version }
}
# a365 setup all fails its own requirement check without these (and its auto-install needs PowerShell Gallery access).
foreach ($module in 'Microsoft.Graph.Authentication', 'Microsoft.Graph.Applications') {
    $found = Get-Module -ListAvailable -Name $module | Sort-Object Version -Descending | Select-Object -First 1
    if ($found) { Add-Result "PowerShell module $module" 'PASS' "$($found.Version) (used by a365 setup all)" }
    else { Add-Result "PowerShell module $module" 'FAIL' "missing; Install-Module $module -Scope CurrentUser (used by a365 setup all)" }
}
$exo = Get-Module -ListAvailable -Name ExchangeOnlineManagement | Sort-Object Version -Descending | Select-Object -First 1
if ($exo) { Add-Result 'PowerShell module ExchangeOnlineManagement' 'PASS' "$($exo.Version) (Purview DLP script after deployment)" }
else { Add-Result 'PowerShell module ExchangeOnlineManagement' 'WARN' 'missing; Install-Module ExchangeOnlineManagement -Scope CurrentUser before running New-MafOboDlpPolicy.ps1' }
if (-not (Get-Command az -ErrorAction SilentlyContinue) -or -not (Get-Command azd -ErrorAction SilentlyContinue)) {
    Write-Fail 'Install the missing tools, then run this check again (the tenant and Azure checks need az and azd).'
    exit 1
}
if ($ToolsOnly) {
    $toolFailures = @($results | Where-Object Status -eq 'FAIL')
    Write-Step "Tools: $($toolFailures.Count) failed"
    if ($toolFailures.Count) {
        Write-Fail 'Install the failed items above (or rerun with -Install), then run this again.'
        exit 1
    }
    Write-Ok 'Tools ready. Next: az login, azd auth login, azd env new, then run this check again without -ToolsOnly.'
    exit 0
}

# --- Account and target ----------------------------------------------------------------------------------------
Write-Step 'Account and target'
$azd = Get-AzdValues
$account = Invoke-Az @('account', 'show') -AllowFailure
if (-not $account) {
    Add-Result 'Azure CLI login' 'FAIL' 'run az login --tenant <tenant>'
}
else {
    if ($azd['AZURE_SUBSCRIPTION_ID'] -and $azd['AZURE_SUBSCRIPTION_ID'] -ne $account.id) {
        Invoke-Native -Exe 'az' -Arguments @('account', 'set', '--subscription', $azd['AZURE_SUBSCRIPTION_ID']) | Out-Null
        $account = Invoke-Az @('account', 'show')
    }
    Add-Result 'Azure CLI login' 'PASS' "$($account.user.name) · tenant $($account.tenantId) · subscription $($account.name)"
    $org = (Invoke-Graph -Path '/v1.0/organization?$select=displayName').value | Select-Object -First 1
    Add-Result 'Tenant' 'INFO' $org.displayName
    $azdStatus = Invoke-Native -Exe 'azd' -Arguments @('auth', 'login', '--check-status') -AllowFailure
    Add-Result 'azd login' ($(if ($azdStatus -match 'Logged in') { 'PASS' } else { 'FAIL' })) ($(if ($azdStatus) { ($azdStatus -split "`n")[0] } else { 'run azd auth login --tenant-id <tenant>' }))
    if (-not $azd['AZURE_ENV_NAME']) { Add-Result 'azd environment' 'WARN' 'none selected; run azd env new <name> (values below use defaults)' }
    else { Add-Result 'azd environment' 'PASS' "$($azd['AZURE_ENV_NAME']) · $($azd['AZURE_LOCATION'])" }
}

if ($account) {
    $me = Invoke-Az @('ad', 'signed-in-user', 'show')

    # --- Entra roles -------------------------------------------------------------------------------------------
    Write-Step 'Entra roles (signed-in user)'
    $userTypeStatus = if ($me.userType -eq 'Guest') { 'WARN' } else { 'PASS' }
    Add-Result 'Account type' $userTypeStatus ($(if ($me.userType -eq 'Guest') { 'guest (external) account: the Agent 365 CLI sign-in may fail; prefer a member account of this tenant' } else { 'member account' }))
    $assigned = (Invoke-Graph -Path "/v1.0/roleManagement/directory/roleAssignments?`$filter=principalId eq '$($me.id)'" -AllowFailure).value.roleDefinitionId
    $has = { param($names) [bool]($names | Where-Object { $assigned -contains $Roles[$_] }) }
    $blueprintOk = & $has @('GlobalAdministrator', 'AgentIdAdministrator', 'AgentIdDeveloper')
    $consentOk = & $has @('GlobalAdministrator', 'PrivilegedRoleAdministrator', 'CloudApplicationAdministrator', 'ApplicationAdministrator')
    Add-Result 'Create Blueprint' ($(if ($blueprintOk) { 'PASS' } else { 'FAIL' })) 'needs Global Admin, Agent ID Administrator or Agent ID Developer (directly assigned)'
    Add-Result 'Grant permissions' ($(if ($consentOk) { 'PASS' } else { 'FAIL' })) 'tenant-wide delegated consent and service principals: Global Admin, Privileged Role Admin, Cloud Application Admin or Application Admin'

    # --- Azure roles -------------------------------------------------------------------------------------------
    Write-Step 'Azure roles (subscription)'
    $azRoles = Invoke-Az @('role', 'assignment', 'list', '--assignee', $me.id, '--scope', "/subscriptions/$($account.id)", '--include-inherited', '--include-groups', '--query', '[].roleDefinitionName') -AllowFailure
    $canCreate = $azRoles -contains 'Owner' -or $azRoles -contains 'Contributor'
    $canAssign = $azRoles -contains 'Owner' -or $azRoles -contains 'User Access Administrator' -or $azRoles -contains 'Role Based Access Control Administrator'
    Add-Result 'Azure resources' ($(if ($canCreate) { 'PASS' } else { 'FAIL' })) "Owner or Contributor (has: $(($azRoles | Sort-Object -Unique) -join ', '))"
    Add-Result 'Azure role assignments' ($(if ($canAssign) { 'PASS' } else { 'FAIL' })) 'Owner, User Access Administrator or RBAC Administrator (AcrPull, OpenAI User for the managed identity)'

    # --- Licences ----------------------------------------------------------------------------------------------
    Write-Step 'Licences'
    $skus = (Invoke-Graph -Path '/v1.0/subscribedSkus').value
    $agentSkus = $skus | Where-Object { $_.servicePlans.servicePlanName -contains 'AGENT_365' -or $_.skuPartNumber -like 'MICROSOFT_AGENT*' }
    Add-Result 'Agent 365 (tenant)' ($(if ($agentSkus) { 'PASS' } else { 'FAIL' })) ($(if ($agentSkus) { ($agentSkus.skuPartNumber -join ', ') } else { 'no Agent 365 licensing found' }))
    $plans = (Invoke-Graph -Path '/v1.0/me/licenseDetails').value.servicePlans | Where-Object { $_.provisioningStatus -eq 'Success' } | ForEach-Object { $_.servicePlanName }
    foreach ($check in @(@('Teams', 'TEAMS1'), @('Microsoft 365 Copilot', 'M365_COPILOT_TEAMS'), @('Exchange (Work IQ Mail)', 'EXCHANGE_S_ENTERPRISE'), @('SharePoint (Work IQ)', 'SHAREPOINTENTERPRISE'))) {
        Add-Result "Your licence: $($check[0])" ($(if ($plans -contains $check[1]) { 'PASS' } else { 'WARN' })) ($(if ($plans -contains $check[1]) { $check[1] } else { "$($check[1]) not assigned to you (needed to test the agent as this user)" }))
    }

    # --- Agent 365 CLI --------------------------------------------------------------------------------------
    Write-Step 'Agent 365 CLI'
    $cliApp = Get-ServicePrincipal 'f54280f4-395e-4ea8-9e48-bf2d4952aa14'
    $tenantCliApp = (Invoke-Graph -Path "/v1.0/applications?`$filter=displayName eq 'Agent 365 CLI'&`$select=appId").value | Select-Object -First 1
    if ($cliApp) { Add-Result 'CLI client app' 'PASS' 'Microsoft-managed Agent 365 CLI app present' }
    elseif ($tenantCliApp) { Add-Result 'CLI client app' 'PASS' "tenant-owned 'Agent 365 CLI' app $($tenantCliApp.appId)" }
    else { Add-Result 'CLI client app' 'FAIL' "neither the Microsoft-managed nor a tenant-owned 'Agent 365 CLI' app; a Global Admin can create one with a365 setup requirements (answer C)" }
    if ($SkipA365Requirements) { Add-Result 'a365 setup requirements' 'INFO' 'skipped' }
    else {
        Write-Info 'Running a365 setup requirements (if a device code appears below, sign in at https://login.microsoft.com/device)…'
        # Run from this environment's own folder: the CLI reads a365.config.json from the current directory, and the
        # project folder may hold another tenant's config.
        $envName = if ($azd['AZURE_ENV_NAME']) { $azd['AZURE_ENV_NAME'] } else { 'default' }
        $a365Dir = Join-Path $ProjectRoot ".azure/$envName/a365"
        New-Item -ItemType Directory -Force -Path $a365Dir | Out-Null
        Push-Location $a365Dir
        try {
            & a365 setup requirements 2>&1 | Tee-Object -Variable requirementLines | Out-Host
            $requirements = $requirementLines | Out-String
        }
        finally { Pop-Location }
        $failed = $LASTEXITCODE -ne 0 -or $requirements -notmatch 'Requirements:' -or $requirements -match '\b[1-9]\d* failed'
        $summary = (($requirements -split "`n") | Where-Object { $_ -match '^\s*(Pass|Warn|Fail):' } | ForEach-Object { $_.Trim() }) -join '; '
        $status = if ($failed) { 'FAIL' } elseif ($requirements -match '(?m)^\s*Warn:') { 'WARN' } else { 'PASS' }
        Add-Result 'a365 setup requirements' $status ($(if ($summary) { $summary } else { ($requirements.Trim() -split "`n" | Select-Object -Last 3) -join ' ' }))
    }

    # --- Names ------------------------------------------------------------------------------------------------
    Write-Step 'Agent name'
    $envName = if ($azd['AZURE_ENV_NAME']) { $azd['AZURE_ENV_NAME'] } else { '<env>' }
    $agentName = if ($azd['AGENT_NAME']) { $azd['AGENT_NAME'] } else { "MAF-OBO-$envName" }
    if ($agentName.Length -gt 20) { Add-Result 'AGENT_NAME' 'FAIL' "'$agentName' is longer than 20 characters" }
    else {
        $ours = Test-Path (Join-Path $ProjectRoot ".azure/$envName/a365/a365.generated.config.json")
        $taken = (Invoke-Graph -Path "/v1.0/applications?`$filter=displayName eq '$agentName Blueprint'&`$select=appId").value
        if ($taken -and -not $ours) { Add-Result 'AGENT_NAME' 'FAIL' "a Blueprint named '$agentName Blueprint' already exists; choose another AGENT_NAME (the CLI finds Blueprints by name)" }
        else { Add-Result 'AGENT_NAME' 'PASS' "'$agentName' ($(if ($taken) { 'this environment''s Blueprint' } else { 'not used in the tenant' }))" }
    }

    # --- Service principals and resource providers ---------------------------------------------------------
    Write-Step 'Service principals and resource providers'
    $needed = [ordered]@{ '00000003-0000-0000-c000-000000000000' = 'Microsoft Graph'; '5a807f24-c9de-44ee-a3a7-329e88a00ffc' = 'Messaging Bot API' }
    foreach ($server in Get-WorkIqServers $azd $ProjectRoot) { $needed[$server.audience] = "Work IQ $($server.mcpServerName)" }
    $azureTools = $azd['ENABLE_AZURE_TOOLS'] -ne 'false'
    if ($azureTools) {
        $needed['18550318-e177-4205-a743-6816d6fcdc3f'] = 'Azure AI Gateway'
        $needed['22bfbae3-f4e7-485f-be43-8cee15065084'] = 'ARM MCP server'
    }
    foreach ($appId in $needed.Keys) {
        $sp = Get-ServicePrincipal $appId
        Add-Result $needed[$appId] ($(if ($sp) { 'PASS' } elseif ($consentOk) { 'INFO' } else { 'FAIL' })) ($(if ($sp) { 'service principal present' } else { 'service principal missing; setup creates it (needs an admin role)' }))
    }
    if ($azureTools) {
        $region = if ($azd['AZURE_LOCATION']) { $azd['AZURE_LOCATION'] } else { '' }
        $gatewayRegions = @(Invoke-Az @('provider', 'show', '-n', 'Microsoft.ApiManagement', '--query', "resourceTypes[?resourceType=='aigateways'].locations[]") -AllowFailure) |
            Where-Object { ($_ -replace ' ', '').ToLower() -eq $region.ToLower() }
        Add-Result 'Azure AI Gateway region' ($(if ($gatewayRegions) { 'PASS' } else { 'FAIL' })) "$region$(if (-not $gatewayRegions) { ' does not offer Azure AI Gateway; choose another AZURE_LOCATION or set ENABLE_AZURE_TOOLS=false' } else { ': gateway for the Azure (ARM MCP) and Learn tools will be created' })"
    }
    else { Add-Result 'Azure tools' 'INFO' 'ENABLE_AZURE_TOOLS=false: no AI Gateway; the agent has no Azure resource or Learn tools' }

    # --- Work IQ servers in the Agent 365 tooling gateway ----------------------------------------------------
    Write-Step 'Work IQ (Agent 365 tooling gateway)'
    $gatewayToken = Invoke-Native -Exe 'az' -Arguments @('account', 'get-access-token', '--resource', 'ea9ffc3e-8a23-4a7d-836d-234d7c7565c1', '--query', 'accessToken', '-o', 'tsv') -AllowFailure
    $catalog = $null
    if ($gatewayToken) {
        try {
            $catalog = (Invoke-RestMethod -Uri 'https://agent365.svc.cloud.microsoft/agents/v2/discoverMCPServers' -Headers @{ Authorization = "Bearer $gatewayToken" } -TimeoutSec 60).mcpServers
        }
        catch { $catalogError = $_.Exception.Message }
    }
    if (-not $catalog) {
        Add-Result 'Work IQ catalog' 'WARN' "couldn't read the tenant's MCP server catalog ($(if ($catalogError) { $catalogError } else { 'no token for Agent Tools' })); check with: CI=true a365 develop list-available"
    }
    else {
        Add-Result 'Work IQ catalog' 'PASS' "$(@($catalog).Count) MCP servers offered to this tenant"
        foreach ($server in Get-WorkIqServers $azd $ProjectRoot) {
            $offered = $catalog | Where-Object { $_.mcpServerName -eq $server.mcpServerName } | Select-Object -First 1
            if (-not $offered) {
                Add-Result $server.mcpServerName 'FAIL' 'not offered to this tenant (blocked in the Microsoft 365 admin center, or not available); remove it from WORKIQ_SERVERS or allow it'
            }
            elseif ($offered.audience -ne $server.audience -or $offered.scope -ne $server.scope) {
                Add-Result $server.mcpServerName 'FAIL' "catalog audience/scope $($offered.audience) $($offered.scope) differ from ToolingManifest.json $($server.audience) $($server.scope)"
            }
            elseif ($offered.connectivityStatus -ne 'Ready') {
                Add-Result $server.mcpServerName 'WARN' "offered but status '$($offered.connectivityStatus)'$(if ($offered.missingConnectionsUrl) { "; set up connections: $($offered.missingConnectionsUrl)" })"
            }
            else { Add-Result $server.mcpServerName 'PASS' "Ready ($($offered.scope))" }
        }
    }
    foreach ($provider in 'Microsoft.ApiManagement', 'Microsoft.App', 'Microsoft.BotService', 'Microsoft.ContainerRegistry', 'Microsoft.CognitiveServices', 'Microsoft.OperationalInsights', 'Microsoft.ManagedIdentity') {
        $state = Invoke-Native -Exe 'az' -Arguments @('provider', 'show', '-n', $provider, '--query', 'registrationState', '-o', 'tsv') -AllowFailure
        Add-Result $provider ($(if ($state -eq 'Registered') { 'PASS' } else { 'INFO' })) ($(if ($state -eq 'Registered') { 'registered' } else { "$state; setup registers it" }))
    }

    # --- Resource group and Microsoft Foundry -----------------------------------------------------------
    Write-Step 'Resource group and Microsoft Foundry (created fresh)'
    $safeEnv = ($envName.ToLower() -replace '[^a-z0-9-]', '-')
    $resourceGroup = if ($azd['AZURE_RESOURCE_GROUP']) { $azd['AZURE_RESOURCE_GROUP'] } else { "rg-$safeEnv" }
    $group = Invoke-Az @('group', 'show', '-n', $resourceGroup) -AllowFailure
    if (-not $group) { Add-Result 'Resource group' 'PASS' "$resourceGroup (new)" }
    elseif ($group.tags.'azd-env-name' -eq $envName) { Add-Result 'Resource group' 'PASS' "$resourceGroup (created earlier by this environment)" }
    else { Add-Result 'Resource group' 'FAIL' "$resourceGroup already exists and isn't this environment's; azd down would delete it. Set AZURE_RESOURCE_GROUP to a new name" }

    $modelName = if ($azd['MODEL_NAME']) { $azd['MODEL_NAME'] } else { 'gpt-5.6-terra' }
    $modelVersion = if ($azd['MODEL_VERSION']) { $azd['MODEL_VERSION'] } else { '2026-07-09' }
    $foundryLocation = if ($azd['FOUNDRY_LOCATION']) { $azd['FOUNDRY_LOCATION'] } else { 'eastus2' }
    $capacity = if ($azd['MODEL_CAPACITY']) { [int]$azd['MODEL_CAPACITY'] } else { 100 }
    $available = Invoke-Az @('cognitiveservices', 'model', 'list', '-l', $foundryLocation, '--query',
        "[?model.name=='$modelName' && model.version=='$modelVersion' && contains(model.skus[].name, 'GlobalStandard')] | [0].model.name") -AllowFailure
    Add-Result 'Model in region' ($(if ($available) { 'PASS' } else { 'FAIL' })) "$modelName $modelVersion GlobalStandard in $foundryLocation$(if (-not $available) { ' not available; set MODEL_NAME / MODEL_VERSION / FOUNDRY_LOCATION' })"
    $usage = (Invoke-Az @('cognitiveservices', 'usage', 'list', '-l', $foundryLocation) -AllowFailure) | Where-Object { $_.name.value -eq "OpenAI.GlobalStandard.$modelName" }
    $free = if ($usage) { [int]($usage.limit - $usage.currentValue) } else { 0 }
    Add-Result 'Model quota' ($(if ($free -ge $capacity) { 'PASS' } else { 'FAIL' })) "$free K TPM free in $foundryLocation, $capacity needed (MODEL_CAPACITY)"
}

# --- Summary -------------------------------------------------------------------------------------------------
$failures = @($results | Where-Object Status -eq 'FAIL')
$warnings = @($results | Where-Object Status -eq 'WARN')
Write-Step "Summary: $($failures.Count) failed, $($warnings.Count) warnings, $(@($results | Where-Object Status -eq 'PASS').Count) passed"
Write-Host @"
  Done in the portals after azd up (not checked here): upload and approve the Teams package in the Microsoft 365
  admin center; Purview DLP + DSPM for AI policies; optional Defender real-time protection.
"@ -ForegroundColor Cyan
if ($failures.Count) {
    Write-Fail 'Fix the failed checks before azd up.'
    exit 1
}
