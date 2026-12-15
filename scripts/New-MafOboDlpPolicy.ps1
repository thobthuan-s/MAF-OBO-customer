<#
.SYNOPSIS
    Creates the Purview DLP policy that blocks sensitive prompts and tool results for this agent.

.DESCRIPTION
    Scopes a DLP policy to the agent's Entra-registered AI app (EnforcementPlanes Application, location = the Agent
    Identity app ID, which is what the agent sends to Purview) and adds a rule that blocks prompts (UploadText) with
    credit card numbers. The agent sends the user's prompt and every tool result as UploadText, so a match stops the
    model call. Replies are audited, not blocked.

    Reads AGENT_NAME and AGENT_IDENTITY_APP_ID from the current azd environment; parameters override them.
    Uses a browser sign-in (Connect-IPPSSession), so run it in your own terminal. Safe to rerun: existing policy and
    rule are kept. The policy takes up to about an hour to apply.
    Pattern: https://learn.microsoft.com/powershell/module/exchange/new-dlpcompliancerule#example-4

.EXAMPLE
    pwsh ./scripts/New-MafOboDlpPolicy.ps1 -UserPrincipalName admin@contoso.onmicrosoft.com
    pwsh ./scripts/New-MafOboDlpPolicy.ps1 -SensitiveInfoTypes 'Credit Card Number','International Banking Account Number (IBAN)' -WhatIf
#>
[CmdletBinding(SupportsShouldProcess)]
param(
    [string] $UserPrincipalName,
    [string] $AgentName,
    [string] $AgentIdentityAppId,
    [string[]] $SensitiveInfoTypes = @('Credit Card Number')
)

$ErrorActionPreference = 'Stop'

if (-not $AgentName -or -not $AgentIdentityAppId) {
    $values = @{}
    foreach ($line in (& azd env get-values 2>$null)) {
        if ($line -match '^([A-Za-z0-9_]+)="?(.*?)"?$') { $values[$Matches[1]] = $Matches[2] }
    }
    if (-not $AgentName) { $AgentName = $values['AGENT_NAME'] }
    if (-not $AgentIdentityAppId) { $AgentIdentityAppId = $values['AGENT_IDENTITY_APP_ID'] }
}
if (-not $AgentName -or -not $AgentIdentityAppId) {
    throw 'AGENT_NAME and AGENT_IDENTITY_APP_ID not found: run from the azd project after azd up, or pass -AgentName and -AgentIdentityAppId.'
}

$policyName = "$AgentName AI DLP"
$ruleName = "$AgentName block sensitive prompts"
Write-Host "ℹ Policy '$policyName' for Agent Identity $AgentIdentityAppId; blocks: $($SensitiveInfoTypes -join ', ')" -ForegroundColor Cyan

Import-Module ExchangeOnlineManagement
$connect = @{ ShowBanner = $false }
if ($UserPrincipalName) { $connect.UserPrincipalName = $UserPrincipalName }
Connect-IPPSSession @connect

$locations = ConvertTo-Json -Compress -Depth 5 @(@{
        Workload = 'Applications'; Location = $AgentIdentityAppId; LocationDisplayName = "$AgentName Identity"
        LocationSource = 'Entra'; LocationType = 'Individual'
        Inclusions = @(@{ Type = 'Tenant'; Identity = 'All' })
    })

if (Get-DlpCompliancePolicy -Identity $policyName -ErrorAction SilentlyContinue) {
    Write-Host "ℹ Policy '$policyName' already exists" -ForegroundColor Cyan
}
elseif ($PSCmdlet.ShouldProcess($policyName, 'New-DlpCompliancePolicy')) {
    New-DlpCompliancePolicy -Name $policyName -Mode Enable -EnforcementPlanes @('Application') -Locations $locations `
        -Comment "Blocks sensitive prompts and tool results sent to the model by $AgentName (created by New-MafOboDlpPolicy.ps1)" | Out-Null
    Write-Host "✓ Created policy '$policyName'" -ForegroundColor Green
}

if (Get-DlpComplianceRule -Identity $ruleName -ErrorAction SilentlyContinue) {
    Write-Host "ℹ Rule '$ruleName' already exists" -ForegroundColor Cyan
}
elseif ($PSCmdlet.ShouldProcess($ruleName, 'New-DlpComplianceRule')) {
    New-DlpComplianceRule -Name $ruleName -Policy $policyName `
        -ContentContainsSensitiveInformation @($SensitiveInfoTypes | ForEach-Object { @{ Name = $_ } }) `
        -GenerateAlert $true `
        -RestrictAccess @(@{ setting = 'UploadText'; value = 'Block' }) | Out-Null
    Write-Host "✓ Created rule '$ruleName'" -ForegroundColor Green
}

if (-not $WhatIfPreference) {
    Get-DlpCompliancePolicy -Identity $policyName | Format-List Name, Mode, Enabled, DistributionStatus, EnforcementPlanes, WhenCreatedUTC
    Get-DlpComplianceRule -Identity $ruleName |
        Format-List Name, Disabled, Mode, @{ n = 'RestrictAccess'; e = { $_.RestrictAccess | ConvertTo-Json -Compress } }
    Write-Host 'ℹ Distribution takes up to about an hour. Check: Get-DlpCompliancePolicy -Identity "<name>" -DistributionDetail' -ForegroundColor Cyan
}
