#Requires -Version 5.0
<#
.SYNOPSIS
    One-click diagnosis for the TLU console (run on the PC).

.DESCRIPTION
    Checks, in order:
      python (PC side, 3.8+)          local IPv4 addresses
      board ping / port 8080          board web API (/api/meta, /api/net, dma.ok)
      ssh / scp (OpenSSH client)      serial port from config.json
      config.json sanity              repo files present
    Every line is either OK / WARN / ERR. WARN means "still workable", ERR means
    "fix this before capturing data".

    Thin wrapper around pc/tlu.ps1 doctor, so there is exactly one
    implementation of the checks.

.EXAMPLE
    .\pc\doctor.ps1
.EXAMPLE
    .\pc\doctor.ps1 -BoardIp 192.168.1.51
    .\pc\doctor.ps1 -Board 2
#>
param(
    [string]$BoardIp = '',
    [string]$Board = ''
)

$ErrorActionPreference = 'Stop'
$tlu = Join-Path $PSScriptRoot 'tlu.ps1'
if (-not (Test-Path $tlu)) { throw ("missing " + $tlu) }

# Hashtable splat: keeps the values on the *named* parameters.
$fwd = @{}
if ($BoardIp) { $fwd['BoardIp'] = $BoardIp }
if ($Board) { $fwd['Board'] = $Board }
& $tlu 'doctor' @fwd
exit $LASTEXITCODE
