# Thin wrapper kept for old shortcuts: capture over Ethernet to this PC.
#
#   .\pc\net-capture.ps1 -Seconds 30
#   .\pc\net-capture.ps1 -Seconds 300 -Decode
#
# Everything (board ip, pc ip, port, serial, out dir) comes from config.json -
# this file has no hardcoded addresses. It just forwards to tlu.ps1 capture.
# ASCII ONLY (Windows PowerShell 5.1 mis-decodes BOM-less UTF-8 as cp936).
param(
    [int]$Seconds = 0,
    [switch]$Decode,
    [switch]$NoStart
)

$ErrorActionPreference = 'Stop'

. (Join-Path $PSScriptRoot '_tlu-common.ps1')

$tlu = Join-Path $PSScriptRoot 'tlu.ps1'
if (-not (Test-Path $tlu)) { throw ('missing ' + $tlu) }

Write-Host 'note: this wrapper just calls .\pc\tlu.ps1 capture' -ForegroundColor DarkGray

$fwd = @('-NoProfile', '-ExecutionPolicy', 'Bypass', '-File', $tlu, 'capture')
if ($Seconds -gt 0) { $fwd += @('-Seconds', "$Seconds") }
if ($Decode) { $fwd += '-Decode' }
if ($NoStart) { $fwd += '-NoStart' }

& powershell @fwd
exit $LASTEXITCODE
