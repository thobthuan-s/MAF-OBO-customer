<#
.SYNOPSIS
    Points the MAF-OBO bot at the baseline app or at the egress-controlled copy (docs/EGRESS-CONTROL.md).

.DESCRIPTION
    The Teams/Copilot agent reaches whichever app the Azure Bot's messaging endpoint names; the manifest doesn't
    change. Switching takes effect on the next message. -Target Status only shows where the bot points now.

.EXAMPLE
    ./scripts/Switch-MafOboTarget.ps1 -Target Egress -BotResourceGroup rg-agent -BotName agent-bot `
        -BaselineApp rg-agent/maf-obo -EgressApp rg-egress-app/maf-obo-egress
#>
[CmdletBinding(SupportsShouldProcess)]
param(
    [Parameter(Mandatory)][ValidateSet('Baseline', 'Egress', 'Status')][string]$Target,
    [Parameter(Mandatory)][string]$BotResourceGroup,
    [Parameter(Mandatory)][string]$BotName,
    [Parameter(Mandatory)][string]$BaselineApp,
    [Parameter(Mandatory)][string]$EgressApp,
    [string]$FirewallResourceGroup,
    [string]$FirewallName
)

$ErrorActionPreference = 'Stop'
. (Join-Path $PSScriptRoot 'MafObo.Common.ps1')

function Get-AppFqdn([string]$App) {
    $group, $name = $App -split '/', 2
    if (-not $name) { throw "Expected <resource-group>/<app-name>, got '$App'" }
    Invoke-Az @('containerapp', 'show', '-g', $group, '-n', $name, '--query', 'properties.configuration.ingress.fqdn', '-o', 'tsv')
}

$apps = @{ Baseline = Get-AppFqdn $BaselineApp; Egress = Get-AppFqdn $EgressApp }
$current = Invoke-Az @('bot', 'show', '-g', $BotResourceGroup, '-n', $BotName, '--query', 'properties.endpoint', '-o', 'tsv')
$currentTarget = ($apps.GetEnumerator() | Where-Object { $current -eq "https://$($_.Value)/api/messages" }).Key
Write-Info "Bot $BotName points at: $(if ($currentTarget) { $currentTarget } else { 'unknown' }) ($current)"
if ($Target -eq 'Status') { return }

if ($Target -eq 'Egress' -and $FirewallName) {
    $state = Invoke-Az @('network', 'firewall', 'show', '-g', $FirewallResourceGroup, '-n', $FirewallName, '--query', 'provisioningState', '-o', 'tsv') -AllowFailure
    if ($state -ne 'Succeeded') {
        Write-Warn "Firewall $FirewallName isn't deployed: the egress app has no outbound access. Deploy infra/egress/firewall.bicep first."
    }
}

$endpoint = "https://$($apps[$Target])/api/messages"
if ($current -eq $endpoint) { Write-Ok "Already on $Target"; return }
$health = Invoke-Native 'curl' @('-s', '-m', '20', '-o', '/dev/null', '-w', '%{http_code}', "https://$($apps[$Target])/api/health") -AllowFailure
if ($health -ne '200') { throw "$Target app health check returned '$health'; not switching." }
if ($PSCmdlet.ShouldProcess($BotName, "Set messaging endpoint to $endpoint")) {
    Invoke-Az @('bot', 'update', '-g', $BotResourceGroup, '-n', $BotName, '--endpoint', $endpoint, '-o', 'none') | Out-Null
    Write-Ok "Bot $BotName now points at $Target ($endpoint). Start a new chat to be sure."
}
