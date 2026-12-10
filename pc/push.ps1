#Requires -Version 5.0
<#
.SYNOPSIS
    One-click git push: commit everything and push to GitHub.

.DESCRIPTION
    git add -A  ->  git commit -m "<message>"  ->  git push
    The default message is "update yyyy-MM-dd HH:mm". Nothing is committed when
    the working tree is clean.

    First time only: create the remote once, then this script just works:
        git remote add origin https://github.com/<you>/<repo>.git
        git push -u origin main

.EXAMPLE
    .\pc\push.ps1
.EXAMPLE
    .\pc\push.ps1 -Message "fix: trigger edge selection"
#>
param(
    [string]$Message = '',
    [switch]$DryRun
)

$ErrorActionPreference = 'Stop'
$repo = Split-Path -Parent $PSScriptRoot

if (-not (Test-Path (Join-Path $repo '.git'))) {
    throw ("not a git repo: " + $repo + " (run git init first)")
}
$git = Get-Command git -ErrorAction SilentlyContinue
if (-not $git) { throw 'git not found in PATH (install Git for Windows)' }

$remote = (& git -C $repo remote) 2>$null
Push-Location $repo
try {
    $changes = (& git status --porcelain) | Where-Object { $_ }
    if (-not $changes) {
        Write-Host '  nothing to commit, working tree clean' -ForegroundColor Green
    } else {
        Write-Host ('  ' + @($changes).Count + ' changed path(s):') -ForegroundColor Cyan
        @($changes) | Select-Object -First 20 | ForEach-Object { Write-Host ('    ' + $_) }
        if (@($changes).Count -gt 20) { Write-Host '    ...' }

        $msg = if ($Message.Trim()) { $Message } else { 'update ' + (Get-Date -Format 'yyyy-MM-dd HH:mm') }
        if ($DryRun) {
            Write-Host ('  dry-run: would commit with message: ' + $msg) -ForegroundColor Yellow
        } else {
            & git add -A
            & git commit -q -m $msg
            Write-Host ('  committed: ' + $msg) -ForegroundColor Green
        }
    }

    if (-not $remote) {
        Write-Host '  no git remote yet; add one first:' -ForegroundColor Yellow
        Write-Host '    git remote add origin https://github.com/<you>/<repo>.git'
        Write-Host '    git push -u origin main'
        exit 2
    }

    if ($DryRun) {
        Write-Host ('  dry-run: would push to ' + ($remote -join ' ')) -ForegroundColor Yellow
        exit 0
    }
    & git push
    if ($LASTEXITCODE -ne 0) { throw 'git push failed (check credentials / network)' }
    Write-Host '  pushed' -ForegroundColor Green
} finally {
    Pop-Location
}
