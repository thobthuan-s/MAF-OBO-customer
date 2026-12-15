# Shared helpers for the MAF-OBO deployment scripts (dot-sourced).

$script:Graph = 'https://graph.microsoft.com'

function Write-Ok([string]$Message) { Write-Host "  ✓ $Message" -ForegroundColor Green }
function Write-Info([string]$Message) { Write-Host "  ℹ $Message" -ForegroundColor Cyan }
function Write-Warn([string]$Message) { Write-Host "  ⚠ $Message" -ForegroundColor Yellow }
function Write-Fail([string]$Message) { Write-Host "  ✗ $Message" -ForegroundColor Red }
function Write-Step([string]$Message) { Write-Host "`n$Message" -ForegroundColor White }

function Invoke-Native {
    # Runs a CLI, returns stdout; throws with stderr on a non-zero exit (unless -AllowFailure).
    param([string]$Exe, [string[]]$Arguments, [switch]$AllowFailure)
    $WhatIfPreference = $false   # scratch files only; callers decide what is a change
    $stderr = [System.IO.Path]::GetTempFileName()
    try {
        $out = & $Exe @Arguments 2> $stderr
        if ($LASTEXITCODE -ne 0) {
            if ($AllowFailure) { return $null }
            throw "$Exe $($Arguments -join ' ') failed ($LASTEXITCODE): $(Get-Content -Raw $stderr)"
        }
        return ($out -join "`n")
    }
    finally { Remove-Item $stderr -Force -ErrorAction SilentlyContinue -WhatIf:$false }
}

function Invoke-Az([string[]]$Arguments, [switch]$AllowFailure) {
    $json = Invoke-Native -Exe 'az' -Arguments ($Arguments + @('-o', 'json')) -AllowFailure:$AllowFailure
    if ([string]::IsNullOrWhiteSpace($json)) { return $null }
    return $json | ConvertFrom-Json
}

function Invoke-Graph {
    param([string]$Method = 'GET', [string]$Path, $Body, [switch]$AllowFailure)
    $arguments = @('rest', '--method', $Method, '--url', "$script:Graph$Path")
    $file = $null
    if ($null -ne $Body) {
        $file = [System.IO.Path]::GetTempFileName()
        $Body | ConvertTo-Json -Depth 20 -Compress | Set-Content -Path $file -NoNewline -WhatIf:$false
        $arguments += @('--body', "@$file", '--headers', 'Content-Type=application/json')
    }
    try { return Invoke-Az $arguments -AllowFailure:$AllowFailure }
    finally { if ($file) { Remove-Item $file -Force -WhatIf:$false } }
}

function Get-AzdValues {
    # Values of the current azd environment; empty when there is none.
    $values = @{}
    $raw = Invoke-Native -Exe 'azd' -Arguments @('env', 'get-values') -AllowFailure
    foreach ($line in ($raw -split "`n")) {
        if ($line -match '^([A-Za-z0-9_]+)="?(.*?)"?$') { $values[$Matches[1]] = $Matches[2] }
    }
    return $values
}

function Get-ServicePrincipal([string]$AppId) {
    $result = Invoke-Graph -Path "/v1.0/servicePrincipals?`$filter=appId eq '$AppId'&`$select=id,appId,displayName"
    return $result.value | Select-Object -First 1
}

function Get-WorkIqServers([hashtable]$Azd, [string]$ProjectRoot) {
    # Work IQ servers the agent uses (WORKIQ_SERVERS), with audience and scope from ToolingManifest.json.
    $names = if ($Azd['WORKIQ_SERVERS']) { $Azd['WORKIQ_SERVERS'] } else { 'mcp_MailTools,mcp_SharePointRemoteServer,mcp_Admin365_GraphTools' }
    $manifest = Get-Content -Raw (Join-Path $ProjectRoot 'ToolingManifest.json') | ConvertFrom-Json
    foreach ($name in $names -split ',') {
        $server = $manifest.mcpServers | Where-Object { $_.mcpServerName -eq $name.Trim() }
        if (-not $server) { throw "WORKIQ_SERVERS lists '$name', which isn't in ToolingManifest.json." }
        $server
    }
}
