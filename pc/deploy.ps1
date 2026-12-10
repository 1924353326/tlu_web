#Requires -Version 5.0
<#
.SYNOPSIS
    One-click push: send the files in board\ to the board and restart the service.

.DESCRIPTION
    What it does (all over ssh/scp, no serial needed):
      1. upload the 7 app files to /tmp/*.new
      2. back up the old ones as *.bak-deploy, swap them in, print md5sums
      3. upload the board-side helpers (net-send.py, rate-probe.py)
      4. restart tlu-web and check the board answers /api/meta again

    If ssh is not available it falls back to the serial console (needs
    board.serialPort in config.json and the COM port plugged in).

    Only the web app is pushed. Driver / init scripts / kernel are board-side
    things: change those with board\install.sh on the board itself.

.EXAMPLE
    .\pc\deploy.ps1
.EXAMPLE
    .\pc\deploy.ps1 -BoardIp 192.168.1.51
    .\pc\deploy.ps1 -Board 2            # index from config.json boards[]
    .\pc\deploy.ps1 -Board all          # same as no argument
#>
param(
    [string]$BoardIp = '',
    [string]$Board = ''
)

$ErrorActionPreference = 'Stop'
$tlu = Join-Path $PSScriptRoot 'tlu.ps1'
if (-not (Test-Path $tlu)) { throw ("missing " + $tlu) }

# Hashtable splat: keeps the values on the *named* parameters.
# (An array splat would pass '-Board' and '2' as positional arguments.)
$fwd = @{}
if ($BoardIp) { $fwd['BoardIp'] = $BoardIp }
if ($Board) { $fwd['Board'] = $Board }

& $tlu 'deploy' @fwd
exit $LASTEXITCODE
