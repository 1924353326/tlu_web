# TLU console - shared helpers.
# ASCII ONLY on purpose: Windows PowerShell 5.1 decodes a BOM-less UTF-8 file as
# cp936 and mangles any non-ASCII byte, which breaks the parser. Keep this file
# ASCII, put Chinese text in .md files or in config.json instead.

$ErrorActionPreference = 'Stop'

function Get-TluRoot {
    # Root of this portable folder (parent of pc\)
    return (Split-Path -Parent $PSScriptRoot)
}

function Get-TluConfig {
    param([string]$Path = '')
    if ([string]::IsNullOrWhiteSpace($Path)) {
        $Path = Join-Path (Get-TluRoot) 'config.json'
    }
    if (-not (Test-Path $Path)) {
        throw ("config.json not found: " + $Path)
    }
    $raw = [IO.File]::ReadAllText($Path, [Text.Encoding]::UTF8)
    return ($raw | ConvertFrom-Json)
}

function Get-LocalIpToward {
    # Which local IPv4 address would reach the board. Auto-detects so the folder
    # keeps working when the PC is moved to another network.
    param([string]$TargetIp, [int]$Port = 8080)
    try {
        $c = New-Object System.Net.Sockets.TcpClient
        $iar = $c.BeginConnect($TargetIp, $Port, $null, $null)
        $ok = $iar.AsyncWaitHandle.WaitOne(1500, $false)
        if ($ok) { $c.EndConnect($iar) } else { $c.Close(); return $null }
        $ip = ($c.Client.LocalEndPoint).Address.ToString()
        $c.Close()
        return $ip
    } catch {
        return $null
    }
}

function Get-AllLocalIpv4 {
    $out = @()
    try {
        $out = Get-NetIPAddress -AddressFamily IPv4 -ErrorAction Stop |
               Where-Object { $_.IPAddress -ne '127.0.0.1' } |
               Select-Object -ExpandProperty IPAddress
    } catch {
        $out = [System.Net.Dns]::GetHostAddresses([System.Net.Dns]::GetHostName()) |
               Where-Object { $_.AddressFamily -eq 'InterNetwork' } |
               ForEach-Object { $_.IPAddressToString }
    }
    return @($out)
}

function Test-BoardReachable {
    param([string]$Ip, [int]$Port = 8080, [int]$TimeoutMs = 2000)
    $c = New-Object System.Net.Sockets.TcpClient
    try {
        $iar = $c.BeginConnect($Ip, $Port, $null, $null)
        $ok = $iar.AsyncWaitHandle.WaitOne($TimeoutMs, $false)
        if ($ok) { $c.EndConnect($iar); return $true }
        return $false
    } catch {
        return $false
    } finally {
        try { $c.Close() } catch { }
    }
}

function Test-ComPort {
    param([string]$Name)
    if ([string]::IsNullOrWhiteSpace($Name)) { return $false }
    return ([System.IO.Ports.SerialPort]::GetPortNames() -contains $Name)
}

function Get-ComPorts {
    return @([System.IO.Ports.SerialPort]::GetPortNames())
}

function Invoke-BoardApi {
    param(
        [string]$BaseUrl,
        [string]$Path,
        [string]$Method = 'GET',
        $Body = $null,
        [int]$TimeoutSec = 10
    )
    $url = $BaseUrl.TrimEnd('/') + $Path
    if ($Method -eq 'GET') {
        return Invoke-RestMethod -Uri $url -TimeoutSec $TimeoutSec
    }
    $json = if ($Body -ne $null) { $Body | ConvertTo-Json -Depth 8 -Compress } else { '{}' }
    return Invoke-RestMethod -Uri $url -Method $Method -Body $json -ContentType 'application/json' -TimeoutSec $TimeoutSec
}

function Write-Step {
    param([string]$Text, [string]$Color = 'Cyan')
    Write-Host $Text -ForegroundColor $Color
}

function Write-Ok   { param([string]$Text) Write-Host ("  OK   " + $Text) -ForegroundColor Green }
function Write-Warn { param([string]$Text) Write-Host ("  WARN " + $Text) -ForegroundColor Yellow }
function Write-Err  { param([string]$Text) Write-Host ("  ERR  " + $Text) -ForegroundColor Red }

function Format-MB {
    param([double]$Bytes)
    return ('{0:N2} MB' -f ($Bytes / 1e6))
}

# ---------------------------------------------------------------- ssh / scp
# The board's dropbear only offers ssh-rsa, and it has no key installed, so we
# use password auth. Windows OpenSSH cannot take a password on stdin, but it
# honours SSH_ASKPASS when there is no terminal; a tiny .bat that echoes the
# password is enough. The file is created per call in TEMP and removed after,
# so no credential is stored in this folder.

function Get-SshExe {
    foreach ($c in @(
        (Join-Path $env:WINDIR 'System32\OpenSSH\ssh.exe'),
        'ssh.exe'
    )) {
        if (Test-Path $c) { return $c }
    }
    $cmd = Get-Command ssh -ErrorAction SilentlyContinue
    if ($cmd) { return $cmd.Source }
    return $null
}

function Get-ScpExe {
    foreach ($c in @(
        (Join-Path $env:WINDIR 'System32\OpenSSH\scp.exe'),
        'scp.exe'
    )) {
        if (Test-Path $c) { return $c }
    }
    $cmd = Get-Command scp -ErrorAction SilentlyContinue
    if ($cmd) { return $cmd.Source }
    return $null
}

function Get-SshOptions {
    # ssh-rsa is refused by modern clients unless re-enabled; dropbear on this
    # board has no ed25519/ecdsa host key.
    return @(
        '-o', 'StrictHostKeyChecking=no',
        '-o', 'UserKnownHostsFile=NUL',
        '-o', 'HostKeyAlgorithms=+ssh-rsa',
        '-o', 'PubkeyAcceptedAlgorithms=+ssh-rsa',
        '-o', 'PreferredAuthentications=password',
        '-o', 'ConnectTimeout=8'
    )
}

function New-AskPass {
    # Returns a temp .bat path that prints the password, and sets the env vars
    # OpenSSH needs to actually use it. Caller must Remove-Item it.
    param([Parameter(Mandatory = $true)][string]$Password)
    $p = Join-Path $env:TEMP ('tlu-askpass-' + [guid]::NewGuid().ToString('N') + '.bat')
    [IO.File]::WriteAllText($p, ("@echo " + $Password + "`r`n"), (New-Object Text.ASCIIEncoding))
    $env:SSH_ASKPASS = $p
    $env:SSH_ASKPASS_REQUIRE = 'force'
    $env:DISPLAY = ''
    return $p
}

function Test-BoardSsh {
    param([string]$Ip, [string]$User = 'root', [string]$Password = 'root')
    $ssh = Get-SshExe
    if (-not $ssh) { return $false }
    $ap = New-AskPass -Password $Password
    # ssh writes its "Permanently added ... to the list of known hosts" banner to
    # stderr; with $ErrorActionPreference='Stop' (set at the top of this file)
    # PowerShell turns that into a terminating error, so relax it for the call.
    $prev = $ErrorActionPreference
    $ErrorActionPreference = 'Continue'
    try {
        $out = & $ssh @(Get-SshOptions) ($User + '@' + $Ip) 'echo TLU_SSH_OK' 2>&1
        return (($out -join "`n") -match 'TLU_SSH_OK')
    } catch {
        return $false
    } finally {
        $ErrorActionPreference = $prev
        Remove-Item $ap -Force -ErrorAction SilentlyContinue
    }
}

function Invoke-BoardSsh {
    # Run one command line on the board over ssh. Returns the merged output.
    param(
        [string]$Ip,
        [string]$Command,
        [string]$User = 'root',
        [string]$Password = 'root',
        [int]$TimeoutSec = 120
    )
    $ssh = Get-SshExe
    if (-not $ssh) { throw 'ssh.exe not found (install OpenSSH client)' }
    $ap = New-AskPass -Password $Password
    $prev = $ErrorActionPreference
    $ErrorActionPreference = 'Continue'
    try {
        $outFile = Join-Path $env:TEMP ('tlu-ssh-' + [guid]::NewGuid().ToString('N') + '.log')
        $p = Start-Process -FilePath $ssh `
            -ArgumentList (@(Get-SshOptions) + @(($User + '@' + $Ip), $Command)) `
            -PassThru -NoNewWindow `
            -RedirectStandardOutput $outFile -RedirectStandardError ($outFile + '.err')
        if (-not $p.WaitForExit($TimeoutSec * 1000)) {
            Stop-Process -Id $p.Id -Force -ErrorAction SilentlyContinue
            throw ('ssh command timed out after ' + $TimeoutSec + 's')
        }
        $out = ''
        if (Test-Path $outFile) { $out = [IO.File]::ReadAllText($outFile) }
        if (Test-Path ($outFile + '.err')) {
            $err = [IO.File]::ReadAllText($outFile + '.err')
            # keep everything except the known-hosts banner
            $err = ($err -split "`n" | Where-Object { $_ -notmatch 'Permanently added' }) -join "`n"
            if ($err.Trim()) { $out = $out + "`n" + $err }
        }
        Remove-Item $outFile, ($outFile + '.err') -Force -ErrorAction SilentlyContinue
        return $out
    } finally {
        $ErrorActionPreference = $prev
        Remove-Item $ap -Force -ErrorAction SilentlyContinue
    }
}

function Send-BoardFile {
    # Upload one local file to the board with scp.
    param(
        [string]$Ip,
        [string]$LocalPath,
        [string]$RemotePath,
        [string]$User = 'root',
        [string]$Password = 'root'
    )
    $scp = Get-ScpExe
    if (-not $scp) { throw 'scp.exe not found (install OpenSSH client)' }
    if (-not (Test-Path $LocalPath)) { throw ('local file missing: ' + $LocalPath) }
    $ap = New-AskPass -Password $Password
    $prev = $ErrorActionPreference
    $ErrorActionPreference = 'Continue'
    try {
        & $scp @(Get-SshOptions) $LocalPath ($User + '@' + $Ip + ':' + $RemotePath) 2>&1 | Out-Null
        if ($LASTEXITCODE -ne 0) { throw ('scp failed for ' + $LocalPath) }
    } finally {
        $ErrorActionPreference = $prev
        Remove-Item $ap -Force -ErrorAction SilentlyContinue
    }
}



function Get-TluTargets {
    <#
        config.json may list several boards:
            "boards": [ { "name": "...", "ip": "...", "serialPort": "COM7" }, ... ]
        Missing per-board fields fall back to the "board" object (webPort,
        sshUser, sshPass, serialBaud, serialPort). When "boards" is absent the
        single "board" object is used, so old configs keep working.
    #>
    param($Config)

    $def = $Config.board
    $src = @()
    if ($Config.boards -and @($Config.boards).Count -gt 0) { $src = @($Config.boards) }
    elseif ($def -and $def.ip) { $src = @($def) }

    $out = @()
    $i = 0
    foreach ($b in $src) {
        $i++
        if (-not $b.ip) { continue }
        $name = if ($b.name) { [string]$b.name } else { 'board' + $i }
        $port = if ($b.webPort) { [int]$b.webPort } else { [int]$def.webPort }
        $user = if ($b.sshUser) { [string]$b.sshUser } else { [string]$def.sshUser }
        $pass = if ($b.sshPass) { [string]$b.sshPass } else { [string]$def.sshPass }
        $ser  = if ($b.serialPort) { [string]$b.serialPort } else { [string]$def.serialPort }
        $baud = if ($b.serialBaud) { [int]$b.serialBaud } else { [int]$def.serialBaud }
        if (-not $baud) { $baud = 115200 }
        if (-not $port) { $port = 8080 }
        $out += [pscustomobject]@{
            Index      = $i
            Name       = $name
            Ip         = [string]$b.ip
            WebPort    = $port
            SshUser    = $user
            SshPass    = $pass
            SerialPort = $ser
            SerialBaud = $baud
            Label      = ('#' + $i + ' ' + $name + ' ' + $b.ip + ':' + $port)
        }
    }
    return $out
}
