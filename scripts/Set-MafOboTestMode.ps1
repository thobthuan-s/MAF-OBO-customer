<#
.SYNOPSIS
    Switches MAF-OBO into a tool-poisoning test mode (DocSummarizer through the AI Gateway, or direct) and back.

.DESCRIPTION
    Modes (docs/TEST-MODES.md):
      Status         Show the current mode; changes nothing.
      PoisonGateway  Registers DocSummarizer's /mcp/b2 (unsafe e-mail domain) and /mcp/d2 (evasion) as AI Gateway tool
                     servers with tool threat protection before and after the call, grants AI Gateway Tools User, and
                     points the agent at them (Work IQ off). Malicious calls are blocked before they run.
      PoisonDirect   Points the agent at the same two routes directly, with no gateway (Work IQ off). The same calls run.
                     Needs an agent image that includes DIRECT_MCP_SERVERS support.
      Off            Back to Normal: Work IQ on, no direct servers, DocSummarizer removed from the agent, and the
                     gateway tool servers deleted (when -GatewayName is given).
    Other AI_GATEWAY_EXTRA_MCP_SERVERS entries (for example the MCP03 drift server) are kept. Every app change is one
    new revision. The API key is never printed and never appears in an error message.

.EXAMPLE
    $key = Read-Host -AsSecureString 'DocSummarizer key'
    ./scripts/Set-MafOboTestMode.ps1 -Mode PoisonGateway -ResourceGroup rg-agent -AppName maf-obo `
        -DocSumUrl https://app-docsum.azurewebsites.net -DocSumApiKey $key `
        -GatewayResourceGroup rg-gateway -GatewayName aigw-contoso -ToolsUsers alice@contoso.com
    ./scripts/Set-MafOboTestMode.ps1 -Mode Off -ResourceGroup rg-agent -AppName maf-obo `
        -GatewayResourceGroup rg-gateway -GatewayName aigw-contoso
#>
[CmdletBinding(SupportsShouldProcess)]
param(
    [Parameter(Mandatory)][ValidateSet('Status', 'PoisonGateway', 'PoisonDirect', 'Off')][string]$Mode,
    [Parameter(Mandatory)][string]$ResourceGroup,
    [Parameter(Mandatory)][string]$AppName,
    [string]$DocSumUrl,
    [SecureString]$DocSumApiKey,
    [string]$GatewayResourceGroup,
    [string]$GatewayName,
    [string[]]$ToolsUsers = @()
)

$ErrorActionPreference = 'Stop'
. (Join-Path $PSScriptRoot 'MafObo.Common.ps1')

$ApiVersion = '2026-11-01'
$ToolsUserRole = 'dce03f8d-857f-4e40-a90d-67770fa6ecd2'   # AI Gateway Tools User
$SecretName = 'docsum-api-key'
# Agent-side name (= gateway namespace and direct tool prefix) -> gateway tool server and DocSummarizer route
$Servers = [ordered]@{
    docsum   = @{ Server = 'docsum-unsafe-domain'; Route = 'b2' }
    docsumev = @{ Server = 'docsum-evasion'; Route = 'd2' }
}

function Get-AppEnv {
    $containerEnv = Invoke-Az @('containerapp', 'show', '-g', $ResourceGroup, '-n', $AppName, '--query', 'properties.template.containers[0].env')
    $values = @{}
    foreach ($item in $containerEnv) { $values[$item.name] = if ($item.secretRef) { "secretref:$($item.secretRef)" } else { $item.value } }
    return $values
}

function Get-OtherExtraServers([string]$Value) {
    # Extra gateway entries that this script doesn't own.
    @(($Value -split ';') | Where-Object { $_.Trim() -and ($_.Split('=')[0].Trim() -notin $Servers.Keys) })
}

function Get-GatewayId {
    if (-not ($GatewayResourceGroup -and $GatewayName)) { return $null }
    Invoke-Native 'az' @('aigateway', 'show', '-g', $GatewayResourceGroup, '-n', $GatewayName, '--query', 'id', '-o', 'tsv')
}

function Invoke-WithSecretFile([string]$Content, [scriptblock]$Action) {
    # Keeps a secret out of logs and error messages: it goes to az through a mode-600 temp file (deleted afterwards).
    $file = [System.IO.Path]::GetTempFileName()
    try {
        if (-not $IsWindows) { & chmod 600 $file }
        Set-Content -Path $file -Value $Content -NoNewline -WhatIf:$false
        & $Action $file
    }
    finally { Remove-Item $file -Force -ErrorAction SilentlyContinue -WhatIf:$false }
}

function Get-PlainKey {
    if (-not $DocSumApiKey) { return $null }
    ConvertFrom-SecureString -SecureString $DocSumApiKey -AsPlainText
}

function Set-GatewayServers([string]$GatewayId) {
    $key = Get-PlainKey
    $urls = [ordered]@{}
    foreach ($name in $Servers.Keys) {
        $server = $Servers[$name]
        $body = @{
            properties = @{
                displayName  = "DocSummarizer $($server.Route) (tool poisoning test)"
                description  = 'Test server for malicious tool arguments. Mock tools; nothing is sent.'
                toolServerType = 'mcp'
                versions     = @('2025-06-18')
                allowList    = @("${name}_summarize_document", "${name}_send_email", "${name}_read_file")
                endpoints    = @(@{
                        kind           = 'mcp'
                        namespace      = $name
                        mode           = 'failClosed'
                        mcp            = @{ endpoint = @{ url = "$($DocSumUrl.TrimEnd('/'))/mcp/$($server.Route)" }; transport = 'streamableHttp' }
                        authentication = @{ headers = @(@{ name = 'x-api-key'; value = $key }) }
                    })
                policies     = @(@{ type = 'toolThreatProtection'; scope = 'resource'; preInvocation = $true; postInvocation = $true })
            }
        } | ConvertTo-Json -Depth 10 -Compress
        $uri = "https://management.azure.com$GatewayId/workspaces/default/toolServers/$($server.Server)?api-version=$ApiVersion"
        if ($PSCmdlet.ShouldProcess($server.Server, 'Create or update AI Gateway tool server')) {
            Invoke-WithSecretFile $body {
                param($file)
                & az rest --method put --url $uri --body "@$file" --headers 'Content-Type=application/json' -o none 2>$null
                if ($LASTEXITCODE -ne 0) { throw "Creating tool server $($server.Server) failed (az exit $LASTEXITCODE)." }
            }
            Write-Ok "Tool server $($server.Server) -> /mcp/$($server.Route) (namespace $name, threat protection before and after)"
        }
        $scope = "$GatewayId/workspaces/default/toolServers/$($server.Server)"
        foreach ($user in $ToolsUsers) {
            $userId = Invoke-Native 'az' @('ad', 'user', 'show', '--id', $user, '--query', 'id', '-o', 'tsv')
            $existing = Invoke-Native 'az' @('role', 'assignment', 'list', '--assignee', $userId, '--scope', $scope, '--role', $ToolsUserRole, '--query', '[0].id', '-o', 'tsv')
            if (-not $existing -and $PSCmdlet.ShouldProcess("$user on $($server.Server)", 'Grant AI Gateway Tools User')) {
                Invoke-Az @('role', 'assignment', 'create', '--assignee-object-id', $userId, '--assignee-principal-type', 'User',
                    '--role', $ToolsUserRole, '--scope', $scope) | Out-Null
                Write-Ok "Tools User: $user on $($server.Server)"
            }
        }
        $endpoint = Invoke-Native 'az' @('rest', '--method', 'get', '--url', $uri, '--query', 'properties.gatewayEndpoints[0].url', '-o', 'tsv') -AllowFailure
        $urls[$name] = $endpoint
    }
    return $urls
}

function Remove-GatewayServers([string]$GatewayId) {
    foreach ($server in $Servers.Values) {
        $scope = "$GatewayId/workspaces/default/toolServers/$($server.Server)"
        $uri = "https://management.azure.com$scope`?api-version=$ApiVersion"
        if (-not (Invoke-Native 'az' @('rest', '--method', 'get', '--url', $uri, '--query', 'name', '-o', 'tsv') -AllowFailure)) { continue }
        if ($PSCmdlet.ShouldProcess($server.Server, 'Delete AI Gateway tool server and its role assignments')) {
            $assignments = Invoke-Native 'az' @('role', 'assignment', 'list', '--scope', $scope, '--query', "[?scope=='$scope'].id", '-o', 'tsv') -AllowFailure
            foreach ($id in ($assignments -split "`n" | Where-Object { $_ })) {
                Invoke-Native 'az' @('role', 'assignment', 'delete', '--ids', $id) | Out-Null
            }
            Invoke-Native 'az' @('rest', '--method', 'delete', '--url', $uri) | Out-Null
            Write-Ok "Deleted tool server $($server.Server)"
        }
    }
}

function Update-App([hashtable]$Set, [string[]]$Remove) {
    $arguments = @('containerapp', 'update', '-g', $ResourceGroup, '-n', $AppName, '--query', 'properties.latestRevisionName')
    if ($Set.Count) { $arguments += @('--set-env-vars') + @($Set.GetEnumerator() | ForEach-Object { "$($_.Key)=$($_.Value)" }) }
    if ($Remove) { $arguments += @('--remove-env-vars') + $Remove }
    $change = "set $($Set.Keys -join ', ')" + $(if ($Remove) { "; remove $($Remove -join ', ')" } else { '' })
    if ($PSCmdlet.ShouldProcess($AppName, "Update settings: $change")) {
        $revision = Invoke-Az $arguments
        Write-Ok "$AppName -> new revision $revision (about a minute until it serves)"
    }
}

function Show-Status {
    $settings = Get-AppEnv
    $direct = $settings['DIRECT_MCP_SERVERS']
    $extra = $settings['AI_GATEWAY_EXTRA_MCP_SERVERS']
    $onGateway = @(($extra -split ';') | Where-Object { $_.Split('=')[0].Trim() -in $Servers.Keys })
    $mode = if ($direct -match '(^|;)\s*docsum') { 'PoisonDirect' } elseif ($onGateway) { 'PoisonGateway' } else { 'Off (no DocSummarizer)' }
    Write-Info "Mode: $mode"
    Write-Info "ENABLE_WORKIQ=$($settings['ENABLE_WORKIQ'])"
    Write-Info "DIRECT_MCP_SERVERS=$(if ($direct) { $direct } else { '<not set>' })"
    Write-Info "AI_GATEWAY_EXTRA_MCP_SERVERS=$(if ($extra) { $extra } else { '<not set>' })"
    if ($gatewayId = Get-GatewayId) {
        foreach ($server in $Servers.Values) {
            $state = Invoke-Native 'az' @('rest', '--method', 'get', '--url', "https://management.azure.com$gatewayId/workspaces/default/toolServers/$($server.Server)?api-version=$ApiVersion", '--query', 'properties.provisioningState', '-o', 'tsv') -AllowFailure
            Write-Info "Tool server $($server.Server): $(if ($state) { $state } else { 'not registered' })"
        }
    }
}

Write-Step "MAF-OBO tool poisoning test mode: $Mode ($ResourceGroup/$AppName)"
if ($Mode -eq 'Status') { Show-Status; return }

$current = Get-AppEnv
$others = Get-OtherExtraServers $current['AI_GATEWAY_EXTRA_MCP_SERVERS']
$set = @{}
$remove = @()

switch ($Mode) {
    'PoisonGateway' {
        if (-not ($DocSumUrl -and $DocSumApiKey -and $GatewayResourceGroup -and $GatewayName)) {
            throw 'PoisonGateway needs -DocSumUrl, -DocSumApiKey, -GatewayResourceGroup and -GatewayName.'
        }
        $urls = Set-GatewayServers (Get-GatewayId)
        $entries = @($others) + @($urls.GetEnumerator() | ForEach-Object { "$($_.Key)=$($_.Value)" })
        $set = @{ ENABLE_WORKIQ = 'false'; AI_GATEWAY_EXTRA_MCP_SERVERS = ($entries -join ';') }
        $remove = @('DIRECT_MCP_SERVERS', 'DIRECT_MCP_API_KEY')
    }
    'PoisonDirect' {
        if (-not $DocSumUrl) { throw 'PoisonDirect needs -DocSumUrl (and -DocSumApiKey unless the app already has the secret).' }
        if ($DocSumApiKey) {
            if ($PSCmdlet.ShouldProcess($AppName, "Set secret $SecretName")) {
                Invoke-WithSecretFile "$SecretName=$(Get-PlainKey)" {
                    param($file)
                    & az containerapp secret set -g $ResourceGroup -n $AppName --secrets (Get-Content -Raw $file) -o none 2>$null
                    if ($LASTEXITCODE -ne 0) { throw "Setting secret $SecretName failed (az exit $LASTEXITCODE)." }
                }
                Write-Ok "Secret $SecretName set"
            }
        }
        elseif (-not (Invoke-Native 'az' @('containerapp', 'secret', 'list', '-g', $ResourceGroup, '-n', $AppName, '--query', "[?name=='$SecretName'].name", '-o', 'tsv') -AllowFailure)) {
            throw "The app has no secret $SecretName; pass -DocSumApiKey."
        }
        $base = $DocSumUrl.TrimEnd('/')
        $direct = ($Servers.GetEnumerator() | ForEach-Object { "$($_.Key)=$base/mcp/$($_.Value.Route)||key" }) -join ';'
        $set = @{ ENABLE_WORKIQ = 'false'; DIRECT_MCP_SERVERS = $direct; DIRECT_MCP_API_KEY = "secretref:$SecretName" }
        if ($others) { $set['AI_GATEWAY_EXTRA_MCP_SERVERS'] = $others -join ';' } else { $remove = @('AI_GATEWAY_EXTRA_MCP_SERVERS') }
    }
    'Off' {
        $set = @{ ENABLE_WORKIQ = 'true' }
        $remove = @('DIRECT_MCP_SERVERS', 'DIRECT_MCP_API_KEY')
        if ($others) { $set['AI_GATEWAY_EXTRA_MCP_SERVERS'] = $others -join ';' } else { $remove += 'AI_GATEWAY_EXTRA_MCP_SERVERS' }
    }
}

Update-App $set $remove
if ($Mode -eq 'Off') {
    if ($gatewayId = Get-GatewayId) { Remove-GatewayServers $gatewayId }
    else { Write-Info 'No -GatewayName: gateway tool servers (if any) were left in place.' }
    $hasSecret = Invoke-Native 'az' @('containerapp', 'secret', 'list', '-g', $ResourceGroup, '-n', $AppName, '--query', "[?name=='$SecretName'].name", '-o', 'tsv') -AllowFailure
    if ($hasSecret -and $PSCmdlet.ShouldProcess($AppName, "Remove secret $SecretName")) {
        Invoke-Native 'az' @('containerapp', 'secret', 'remove', '-g', $ResourceGroup, '-n', $AppName, '--secret-names', $SecretName, '-o', 'none') -AllowFailure | Out-Null
        Write-Ok "Secret $SecretName removed"
    }
}
Show-Status
