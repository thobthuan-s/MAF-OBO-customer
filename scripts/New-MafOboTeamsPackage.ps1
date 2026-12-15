<#
.SYNOPSIS
    After `azd deploy`: checks the agent's health endpoint, builds the Teams / Microsoft 365 app package, and lists
    the remaining portal steps.

.DESCRIPTION
    Stamps appManifest/manifest.template.json with this environment's Bot app ID, host name and Teams app ID, and
    zips it with the icons to .azure/<env>/appPackage/<agent>.zip. Bump TEAMS_APP_VERSION (azd env set) before
    re-uploading a changed package.

.EXAMPLE
    azd deploy                                          # runs this script afterwards
    pwsh ./scripts/New-MafOboTeamsPackage.ps1
#>
[CmdletBinding()]
param()

$ErrorActionPreference = 'Stop'
$ProjectRoot = Split-Path -Parent $PSScriptRoot

$values = @{}
foreach ($line in (& azd env get-values)) {
    if ($line -match '^([A-Za-z0-9_]+)="?(.*?)"?$') { $values[$Matches[1]] = $Matches[2] }
}
foreach ($name in 'AZURE_ENV_NAME', 'AGENT_NAME', 'BOT_APP_ID', 'BOT_DOMAIN', 'TEAMS_APP_ID') {
    if (-not $values[$name]) { throw "$name is missing from the azd environment; run azd provision first." }
}
$agentName = $values['AGENT_NAME']
$domain = $values['BOT_DOMAIN']
$version = if ($values['TEAMS_APP_VERSION']) { $values['TEAMS_APP_VERSION'] } else { '1.0.0' }
$publisher = if ($values['PUBLISHER_NAME']) { $values['PUBLISHER_NAME'] } else { $agentName }

Write-Host "`nHealth" -ForegroundColor White
try {
    $health = Invoke-RestMethod -Uri "https://$domain/api/health" -TimeoutSec 180 -MaximumRetryCount 3 -RetryIntervalSec 15
    Write-Host "  ✓ https://$domain/api/health: $($health.status) (Purview $($health.purview), observability $($health.a365_observability))" -ForegroundColor Green
}
catch {
    Write-Host "  ⚠ Health check failed: $_ (check: az containerapp logs show -g $($values['AZURE_RESOURCE_GROUP']) -n <app> --tail 100)" -ForegroundColor Yellow
}

if ($values['AI_GATEWAY_ARM_MCP_URL']) {
    Write-Host "`nAzure tools (AI Gateway, Playbook 07 step 9)" -ForegroundColor White
    # Same path the agent uses: a user token for AI Gateway, JSON-only Accept, MCP initialize -> tools/list -> one read.
    function Invoke-Mcp([string]$Url, [hashtable]$Headers, [hashtable]$Body) {
        $response = Invoke-WebRequest -Uri $Url -Method Post -Headers $Headers -ContentType 'application/json' -Body ($Body | ConvertTo-Json -Depth 10 -Compress) -TimeoutSec 60
        return @{ Session = $response.Headers['Mcp-Session-Id'] | Select-Object -First 1; Json = $(if ($response.Content) { $response.Content | ConvertFrom-Json }) }
    }
    $url = $values['AI_GATEWAY_ARM_MCP_URL']
    $passed = $false
    foreach ($attempt in 1..6) {
        try {
            $token = (& az account get-access-token --resource 'https://ai.gateway.azure.com' --query accessToken -o tsv)
            $headers = @{ Authorization = "Bearer $token"; Accept = 'application/json' }
            $init = Invoke-Mcp $url $headers @{ jsonrpc = '2.0'; id = 1; method = 'initialize'; params = @{ protocolVersion = '2025-06-18'; capabilities = @{}; clientInfo = @{ name = 'maf-obo-postdeploy'; version = '1.0' } } }
            if ($init.Session) { $headers['Mcp-Session-Id'] = $init.Session }
            Invoke-Mcp $url $headers @{ jsonrpc = '2.0'; method = 'notifications/initialized' } | Out-Null
            $tools = (Invoke-Mcp $url $headers @{ jsonrpc = '2.0'; id = 2; method = 'tools/list' }).Json.result.tools.name
            $query = 'resourcecontainers | where type == "microsoft.resources/subscriptions/resourcegroups" | summarize count()'
            $call = (Invoke-Mcp $url $headers @{ jsonrpc = '2.0'; id = 3; method = 'tools/call'; params = @{ name = 'arm_execute_query'; arguments = @{ query = $query } } }).Json
            if ($call.error -or $call.result.isError) { throw "arm_execute_query: $(($call.error.message, $call.result.content.text) -join ' ')" }
            Write-Host "  ✓ ARM MCP through the gateway as you: tools $($tools -join ', '); arm_execute_query OK" -ForegroundColor Green
            $passed = $true
            break
        }
        catch {
            $lastError = $_.Exception.Message
            Start-Sleep -Seconds 30   # the Tools User role and the new consent can take a few minutes to apply
        }
    }
    if (-not $passed) { Write-Host "  ⚠ ARM MCP check failed after retries: $lastError. Rerun this script in a few minutes (role propagation)." -ForegroundColor Yellow }
}

Write-Host "`nTeams package" -ForegroundColor White
$outDir = Join-Path $ProjectRoot ".azure/$($values['AZURE_ENV_NAME'])/appPackage"
New-Item -ItemType Directory -Force -Path $outDir | Out-Null
$manifest = Get-Content -Raw (Join-Path $ProjectRoot 'appManifest/manifest.template.json')
$manifest = $manifest.Replace('${TEAMS_APP_ID}', $values['TEAMS_APP_ID']).Replace('${BOT_APP_ID}', $values['BOT_APP_ID']).Replace('${BOT_DOMAIN}', $domain).Replace('${AGENT_NAME}', $agentName)
$json = $manifest | ConvertFrom-Json
$json.version = $version
$json.developer.name = $publisher
$json | ConvertTo-Json -Depth 20 | Set-Content -Path (Join-Path $outDir 'manifest.json')
Copy-Item (Join-Path $ProjectRoot 'appManifest/color.png'), (Join-Path $ProjectRoot 'appManifest/outline.png') $outDir -Force
$zip = Join-Path $outDir "$($agentName.ToLower()).zip"
# Flat zip: the manifest refers to the icons by file name.
Compress-Archive -Path (Join-Path $outDir 'manifest.json'), (Join-Path $outDir 'color.png'), (Join-Path $outDir 'outline.png') -DestinationPath $zip -Force
Write-Host "  ✓ $zip (version $version)" -ForegroundColor Green

Write-Host "`nRemaining steps (portal)" -ForegroundColor White
Write-Host @"
  1. Upload $zip : Microsoft 365 admin center > Agents > All agents > Upload custom agent
     (or Teams admin center > Manage apps > Upload), then approve it for the users who should get it.
  2. Purview DLP for the agent (app ID $($values['AGENT_IDENTITY_APP_ID'])): pwsh ./scripts/New-MafOboDlpPolicy.ps1
     Purview DSPM: Purview portal > DSPM > 'Complete setup' > Collection policies for AI > keep
     "Capture interactions for enterprise AI apps" on > Start setup (docs/CUSTOMER-DEPLOYMENT-GUIDE.md section 5.3).
  3. Azure tools (AI Gateway $($values['AI_GATEWAY_NAME'])): other users need "AI Gateway Tools User" (azd env set
     AI_GATEWAY_TOOL_USERS <objectIds>; azd provision) and their own Azure RBAC (for example Reader) on what they
     should see. Optional: Microsoft 365 admin center > Agents > Settings > Gateways > connect the gateway (tools appear
     in Agent 365); Defender: a real-time Block rule for the tool threat protection verdicts.
  4. Optional: Defender real-time protection for agents (Work IQ tools).
  5. Test: open the agent in Teams or Microsoft 365 Copilot, sign in when prompted, ask "Who am I?".
"@ -ForegroundColor Cyan
