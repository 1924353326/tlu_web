# TLU console - one entry point for everything on the PC side.
#
#   .\pc\tlu.ps1 doctor                 check python / network / board / serial
#   .\pc\tlu.ps1 serve                  run the web UI locally in --sim mode
#   .\pc\tlu.ps1 deploy                 push board\ files to the board (needs serial)
#   .\pc\tlu.ps1 init                   configure the board trigger chain (needed after every power-up)
#   .\pc\tlu.ps1 capture -Seconds 30    stream to this PC, then optionally decode
#   .\pc\tlu.ps1 decode <file.bin>      decode a .bin into .csv
#   .\pc\tlu.ps1 info                   print resolved config
#
# ASCII ONLY (see _tlu-common.ps1 for why).

param(
    [Parameter(Position = 0)]
    [string]$Action = 'doctor',

    [Parameter(Position = 1)]
    [string]$Arg1 = '',

    [int]$Seconds = 0,
    [int]$Port = 0,
    [string]$Out = '',
    [string]$HostIp = '',
    [switch]$Decode,
    [switch]$NoStart,
    [switch]$CheckOnly,
    [string]$Bind = '127.0.0.1',
    [int]$WebPort = 0,
    [string]$ComPort = '',
    [string]$BoardIp = '',
    [string]$Board = '',
    [switch]$All
)

. (Join-Path $PSScriptRoot '_tlu-common.ps1')

$root = Get-TluRoot
$cfg = Get-TluConfig

# --- targets ---------------------------------------------------------------
# config.json may list several boards under "boards". Single-board commands use
# one target (default: the first entry); doctor / deploy cover every entry
# unless -Board / -BoardIp selects a subset.
$targets = @(Get-TluTargets $cfg)
if ($targets.Count -eq 0) { throw 'config.json: neither "boards" nor "board" is configured' }

if ($BoardIp) {
    $sel = @($targets | Where-Object { $_.Ip -eq $BoardIp })
    if ($sel.Count -eq 0) {
        $sel = @([pscustomobject]@{
            Index = 0; Name = 'cli'; Ip = $BoardIp; WebPort = [int]$cfg.board.webPort
            SshUser = $cfg.board.sshUser; SshPass = $cfg.board.sshPass
            SerialPort = $ComPort; SerialBaud = [int]$cfg.board.serialBaud
            Label = ('#cli ' + $BoardIp)
        })
    }
} elseif ($All -or $Board -eq 'all') {
    $sel = $targets
} elseif ($Board) {
    $sel = @($targets | Where-Object {
        $_.Name -eq $Board -or $_.Ip -eq $Board -or ([string]$_.Index) -eq $Board
    })
    if ($sel.Count -eq 0) {
        $known = ($targets | ForEach-Object { $_.Label }) -join '; '
        throw ('no board matches -Board ' + $Board + '  (known: ' + $known + ')')
    }
} else {
    # doctor / deploy cover every configured board; other commands act on the first one
    $multi = ($Action.ToLower() -eq 'doctor') -or ($Action.ToLower() -eq 'deploy')
    if ($multi) { $sel = $targets } else { $sel = @($targets[0]) }
}

$boardIp    = $sel[0].Ip
$boardPort  = [int]$sel[0].WebPort
$serialPort = if ($ComPort) { $ComPort } else { $sel[0].SerialPort }
$serialBaud = [int]$sel[0].SerialBaud
$boardUser  = $sel[0].SshUser
$boardPass  = $sel[0].SshPass
$pcPort     = if ($Port) { $Port } else { [int]$cfg.pc.netPort }
$streamSecs = if ($Seconds) { $Seconds } else { [int]$cfg.stream.seconds }
$skip       = [int]$cfg.stream.skip

$outDir = if ($Out) { $Out } else { Join-Path $root $cfg.pc.outDir }

$baseUrl = 'http://' + $boardIp + ':' + $boardPort

function Use-Board {
    param($Target)
    $script:boardIp    = $Target.Ip
    $script:boardPort  = [int]$Target.WebPort
    $script:serialPort = if ($ComPort) { $ComPort } else { $Target.SerialPort }
    $script:boardUser  = $Target.SshUser
    $script:boardPass  = $Target.SshPass
    $script:baseUrl    = 'http://' + $Target.Ip + ':' + $Target.WebPort
}
$baseUrl = 'http://' + $boardIp + ':' + $boardPort

function Get-PcIpForBoard {
    if ($HostIp) { return $HostIp }
    if ($cfg.pc.ip -and $cfg.pc.ip -ne 'auto') { return $cfg.pc.ip }
    $auto = Get-LocalIpToward -TargetIp $boardIp -Port $boardPort
    if ($auto) { return $auto }
    return ($(Get-AllLocalIpv4) | Select-Object -First 1)
}

function Invoke-DoctorHost {
    Write-Step '--- 1. python ---'
    $py = Get-Command python -ErrorAction SilentlyContinue
    if ($py) {
        $ver = (& python --version 2>&1) -join ' '
        Write-Ok ($py.Source + '  ' + $ver)
    } else {
        Write-Err 'python not found in PATH (python 3 required)'
    }

    Write-Step '--- 2. local addresses ---'
    foreach ($a in Get-AllLocalIpv4) { Write-Host ('  ' + $a) }
    $pcIp = Get-PcIpForBoard
    Write-Host ('  -> will advertise ' + $pcIp + ' to the board') -ForegroundColor DarkGray

    Write-Step '--- 5. files ---'
    foreach ($p in @('board\index.html', 'board\tlu_web.py', 'board\tlu_hw.py', 'board\tlu_regmap.py', 'board\tlu_wr.py', 'board\regmap-tlu.json', 'board\regmap-wr.json')) {
        $f = Join-Path $root $p
        if (Test-Path $f) { Write-Ok $p } else { Write-Err ('missing ' + $p) }
    }
}

function Invoke-DoctorBoard {
    param($Target, [int]$Pos, [int]$Total)

    Use-Board $Target
    Write-Step ('--- 3.' + $Pos + ' board ' + $Pos + '/' + $Total + ': ' + $Target.Label + ' ---')

    if (Test-BoardReachable -Ip $boardIp -Port $boardPort) {
        Write-Ok 'reachable'
        try {
            $s = Invoke-BoardApi -BaseUrl $baseUrl -Path '/api/net' -TimeoutSec 6
            $d = $s.dma
            if ($d -and $d.ok) {
                $mb = [math]::Round($d.buf_len / 1MB, 2)
                Write-Ok ('dma ring: ' + $d.period_size + ' B x ' + $d.num_periods + ' = ' + $mb + ' MB')
            } else {
                Write-Warn 'dma ring not available (module not loaded?)'
            }
            try {
                $m = Invoke-BoardApi -BaseUrl $baseUrl -Path '/api/meta' -TimeoutSec 6
                if ($m.host) { Write-Ok ('meta ' + $m.version + '  host ' + $m.host) }
            } catch { }
            $h = $null
            try { $h = Invoke-BoardApi -BaseUrl $baseUrl -Path '/api/hw' -TimeoutSec 6 } catch { }
            if ($h -and $h.has_module) { Write-Ok 'tlu_dma_cyclic loaded' }
        } catch {
            Write-Warn ('board answered but /api/net failed: ' + $_.Exception.Message)
        }
    } else {
        Write-Err 'unreachable (check cable, board IP, and that tlu-web is running)'
        $script:doctorFails++
    }

    if ($Target.SerialPort) {
        if (Test-ComPort -Name $Target.SerialPort) {
            Write-Ok ($Target.SerialPort + ' present (serial fallback)')
        } else {
            Write-Warn ($Target.SerialPort + ' not found (no serial fallback for this board)')
        }
    }
}

function Invoke-DoctorAll {
    $script:doctorFails = 0
    Invoke-DoctorHost
    $i = 0
    foreach ($t in $sel) { $i++; Invoke-DoctorBoard $t $i @($sel).Count }

    Write-Step ('--- summary: ' + @($sel).Count + ' board(s) ---')
    foreach ($t in $sel) { Write-Host ('  ' + $t.Label) }
    if ($script:doctorFails -gt 0) {
        Write-Err (([string]$script:doctorFails) + ' board(s) unreachable')
        exit 1
    }
    Write-Ok ('all ' + @($sel).Count + ' board(s) reachable')
}

function Invoke-Info {
    Write-Host ('root      : ' + $root)
    Write-Host ('config    : ' + (Join-Path $root 'config.json'))
    Write-Host ('boards    : ' + @($targets).Count)
    foreach ($t in $targets) { Write-Host ('            ' + $t.Label + '   serial ' + $t.SerialPort) }
    Write-Host ('selected  : ' + (($sel | ForEach-Object { $_.Label }) -join ', '))
    Write-Host ('board     : ' + $boardIp + ':' + $boardPort)
    Write-Host ('serial    : ' + $serialPort + ' @' + $serialBaud)
    Write-Host ('pc ip     : ' + (Get-PcIpForBoard))
    Write-Host ('net port  : ' + $pcPort)
    Write-Host ('out dir   : ' + $outDir)
    Write-Host ('stream    : ' + $streamSecs + ' s, skip=' + $skip)
}
function Test-TcpPortFree([string]$BindAddr, [int]$Port) {
    # bind for real: cheaper than Test-NetConnection and opens no connection
    $ip = $null
    if (-not [System.Net.IPAddress]::TryParse($BindAddr, [ref]$ip)) { return $false }
    $listener = $null
    try {
        $listener = New-Object System.Net.Sockets.TcpListener($ip, $Port)
        $listener.Start()
        $listener.Stop()
        return $true
    } catch {
        if ($listener) { try { $listener.Stop() } catch { } }
        return $false
    }
}
function Invoke-Serve {
    $want = if ($WebPort) { [int]$WebPort } else { 8080 }
    $p = $want
    if (-not (Test-TcpPortFree $Bind $p)) {
        $p = 0
        for ($i = 1; $i -le 20; $i++) {
            if (Test-TcpPortFree $Bind ($want + $i)) { $p = $want + $i; break }
        }
        if ($p -eq 0) {
            Write-Host ('port ' + $want + '..' + ($want + 20) + ' are all busy; pick one with -WebPort') -ForegroundColor Red
            return
        }
        Write-Host ('port ' + $want + ' is busy (another program holds it), using ' + $p) -ForegroundColor Yellow
    }
    $script = Join-Path $root 'board\tlu_web.py'
    Write-Step ('serving ' + $Bind + ':' + $p + ' in sim mode (no hardware)')
    Write-Host ('  open http://' + $Bind + ':' + $p + '/') -ForegroundColor Green
    Write-Host '  Ctrl+C to stop' -ForegroundColor DarkGray
    & python $script --sim -b $Bind -p $p
}

function Invoke-DeployOne {
    $script:deployOk = $false
    $transferred = $false

    # Push board\ payload to /opt/tlu-web and restart the service.
    # Preferred path: scp over ssh (password auth via askpass).
    # Fallback: the serial console, which needs board.serialPort to exist.
    $boardDir = Join-Path $root 'board'
    $files = @('index.html', 'tlu_web.py', 'tlu_hw.py', 'tlu_regmap.py', 'tlu_wr.py', 'regmap-tlu.json', 'regmap-wr.json')
    foreach ($f in $files) {
        if (-not (Test-Path (Join-Path $boardDir $f))) { throw ('missing board\' + $f) }
    }

    $hasSsh = Test-BoardSsh -Ip $boardIp -User $boardUser -Password $boardPass
    if ($hasSsh) {
        Write-Step '[1/4] uploading the web app over scp'
        foreach ($f in $files) {
            Send-BoardFile -Ip $boardIp -LocalPath (Join-Path $boardDir $f) `
                -RemotePath ('/tmp/' + $f + '.new') `
                -User $boardUser -Password $boardPass
            Write-Ok $f
        }

        Write-Step '[2/4] installing and restarting'
        # NOTE: join with real newlines, not '; ' - a shell "for ... do" cannot
        # be followed by a semicolon ('do;' is a syntax error on busybox sh).
        $remote = @(
            'cd /opt/tlu-web || exit 1',
            'ok=1',
            'for f in index.html tlu_web.py tlu_hw.py tlu_regmap.py tlu_wr.py regmap-tlu.json regmap-wr.json',
            'do',
            '  if [ -s /tmp/$f.new ]; then',
            '    cp -f $f $f.bak-deploy',
            '    cp -f /tmp/$f.new $f',
            '    rm -f /tmp/$f.new',
            '  else',
            '    echo "EMPTY $f"',
            '    ok=0',
            '  fi',
            'done',
            '[ $ok -eq 1 ] && echo DEPLOY_OK || echo DEPLOY_FAIL',
            'md5sum index.html tlu_web.py tlu_hw.py tlu_regmap.py tlu_wr.py regmap-tlu.json regmap-wr.json',
            'sync',
            '/etc/init.d/tlu-web restart',
            'sleep 3',
            'echo DEPLOY_DONE'
        ) -join "`n"
        $outTxt = Invoke-BoardSsh -Ip $boardIp -Command $remote `
            -User $boardUser -Password $boardPass -TimeoutSec 180
        if ($outTxt -match 'DEPLOY_OK') { $transferred = $true }
        $outTxt -split "`n" | Where-Object { $_ -match '^\s*(DEPLOY_OK|DEPLOY_DONE|EMPTY\s.*|[0-9a-f]{32}\s.*)$' } |
            ForEach-Object { Write-Host ('  ' + $_.Trim()) }
        if ($outTxt -notmatch 'DEPLOY_OK') { Write-Err 'deploy did not report DEPLOY_OK' }

        Write-Step '[3/4] uploading board-side helper scripts'
        # net-send.py / rate-probe.py live under /home/root/ps-tlu, not /opt/tlu-web.
        Invoke-BoardSsh -Ip $boardIp -Command 'mkdir -p /home/root/ps-tlu/dma_sg_mode /home/root/ps-tlu/tlu_reg_demo && echo MKDIR_OK' `
            -User $boardUser -Password $boardPass -TimeoutSec 30 | Out-Null
        $aux = @(
            @{ Local = 'net-send.py';   Remote = '/home/root/ps-tlu/net-send.py' },
            @{ Local = 'rate-probe.py'; Remote = '/home/root/ps-tlu/rate-probe.py' },
            @{ Local = 'tlu-dma-probe'; Remote = '/home/root/ps-tlu/dma_sg_mode/tlu-dma-probe' },
            @{ Local = 'dac\tlu_regtool'; Remote = '/home/root/ps-tlu/tlu_reg_demo/tlu_regtool' }
        )
        foreach ($a in $aux) {
            $lp = Join-Path $boardDir $a.Local
            if (-not (Test-Path $lp)) { Write-Warn ('missing board\' + $a.Local); continue }
            try {
                Send-BoardFile -Ip $boardIp -LocalPath $lp -RemotePath ($a.Remote + '.new') `
                    -User $boardUser -Password $boardPass
                Invoke-BoardSsh -Ip $boardIp -Command ('mv -f ' + $a.Remote + '.new ' + $a.Remote + ' && chmod 755 ' + $a.Remote + ' && echo AUX_OK ' + $a.Local) `
                    -User $boardUser -Password $boardPass -TimeoutSec 60 | Out-Null
                Write-Ok $a.Local
            } catch {
                Write-Warn ($a.Local + ': ' + $_.Exception.Message)
            }
        }
    } else {
        Write-Warn 'ssh unavailable, falling back to the serial console'
        if (-not (Test-ComPort -Name $serialPort)) {
            throw ('serial port ' + $serialPort + ' not found either - cannot deploy')
        }
        $pcIp = Get-PcIpForBoard
        $servePort = 8899

        Write-Step ('[1/4] serving ' + $boardDir + ' on ' + $pcIp + ':' + $servePort)
        $http = Start-Process -FilePath 'python' `
            -ArgumentList @('-m', 'http.server', "$servePort", '--bind', $pcIp) `
            -WorkingDirectory $boardDir -PassThru -WindowStyle Hidden
        Start-Sleep -Seconds 2

        try {
            Write-Step '[2/4] pulling files on the board over serial'
            $tmp = Join-Path $env:TEMP ('tlu-deploy-' + (Get-Date -Format 'yyyyMMdd-HHmmss') + '.txt')
            $src = 'http://' + $pcIp + ':' + $servePort
            $lines = @(
                'cd /opt/tlu-web || exit 1',
                ('wget -q -O /tmp/index.new ' + $src + '/index.html'),
                ('wget -q -O /tmp/tlu_web.new ' + $src + '/tlu_web.py'),
                ('wget -q -O /tmp/tlu_hw.new ' + $src + '/tlu_hw.py'),
                ('wget -q -O /tmp/tlu_regmap.new ' + $src + '/tlu_regmap.py'),
                ('wget -q -O /tmp/tlu_wr.new ' + $src + '/tlu_wr.py'),
                ('wget -q -O /tmp/regmap-tlu.new ' + $src + '/regmap-tlu.json'),
                ('wget -q -O /tmp/regmap-wr.new ' + $src + '/regmap-wr.json'),
                'if [ -s /tmp/index.new ] && [ -s /tmp/tlu_web.new ] && [ -s /tmp/tlu_hw.new ] && [ -s /tmp/tlu_regmap.new ] && [ -s /tmp/tlu_wr.new ] && [ -s /tmp/regmap-tlu.new ] && [ -s /tmp/regmap-wr.new ]; then',
                '  cp -f index.html index.html.bak-deploy',
                '  cp -f tlu_web.py tlu_web.py.bak-deploy',
                '  cp -f tlu_hw.py tlu_hw.py.bak-deploy',
                '  cp -f tlu_regmap.py tlu_regmap.py.bak-deploy',
                '  cp -f tlu_wr.py tlu_wr.py.bak-deploy',
                '  cp -f regmap-tlu.json regmap-tlu.json.bak-deploy',
                '  cp -f regmap-wr.json regmap-wr.json.bak-deploy',
                '  cp -f /tmp/index.new index.html',
                '  cp -f /tmp/tlu_web.new tlu_web.py',
                '  cp -f /tmp/tlu_hw.new tlu_hw.py',
                '  cp -f /tmp/tlu_regmap.new tlu_regmap.py',
                '  cp -f /tmp/tlu_wr.new tlu_wr.py',
                '  cp -f /tmp/regmap-tlu.new regmap-tlu.json',
                '  cp -f /tmp/regmap-wr.new regmap-wr.json',
                '  echo DEPLOY_OK',
                'else',
                '  echo DEPLOY_FAIL',
                'fi',
                'md5sum index.html tlu_web.py tlu_hw.py tlu_regmap.py tlu_wr.py regmap-tlu.json regmap-wr.json',
                'sync',
                '/etc/init.d/tlu-web restart',
                'sleep 3',
                'echo DEPLOY_DONE'
            )
            Set-Content -Path $tmp -Value $lines -Encoding ASCII

            $ser = Join-Path $PSScriptRoot 'serial-login-run.ps1'
            $outTxt = & powershell -NoProfile -ExecutionPolicy Bypass -File $ser `
                -Port $serialPort -Baud $serialBaud -CmdFile $tmp -WaitMs 1600 -MaxWaitSec 90 2>&1
            if (($outTxt -join "`n") -match 'DEPLOY_OK') { $transferred = $true }
            $outTxt | Select-String -Pattern 'DEPLOY_OK|DEPLOY_FAIL|^[0-9a-f]{32}|DEPLOY_DONE' |
                ForEach-Object { Write-Host ('  ' + $_.Line) }
            Remove-Item $tmp -Force -ErrorAction SilentlyContinue
        } finally {
            Write-Step '[3/4] stopping the local http server'
            if ($http -and -not $http.HasExited) { Stop-Process -Id $http.Id -Force -ErrorAction SilentlyContinue }
        }
    }

    Write-Step '[4/4] verifying'
    Start-Sleep -Seconds 2

    $boardsOk = $true
    if (Test-BoardReachable -Ip $boardIp -Port $boardPort) {
        $m = Invoke-BoardApi -BaseUrl $baseUrl -Path '/api/meta' -TimeoutSec 8
        Write-Ok ('board answering, meta version = ' + $m.version)
    } else {
        Write-Err 'board did not come back after restart'
        $boardsOk = $false
    }

    $remote = @{}
    foreach ($ln in ((($outTxt -join "`n") -split "`n"))) {
        if ($ln -match '^([0-9a-f]{32})\s+\*?(.+?)\s*$') { $remote[$Matches[2]] = $Matches[1] }
    }
    $bad = 0
    foreach ($f in $files) {
        $l = (Get-FileHash -Algorithm MD5 -Path (Join-Path $boardDir $f)).Hash.ToLower()
        if (-not $remote.ContainsKey($f)) { Write-Err ($f + ': the board returned no md5'); $bad++; continue }
        if ($remote[$f] -ne $l) { Write-Err ($f + ': local ' + $l + ' != board ' + $remote[$f]); $bad++ }
    }
    if ($bad -eq 0 -and $remote.Count -gt 0) {
        Write-Ok ('md5 identical on the board (' + $files.Count + ' files)')
    } elseif ($remote.Count -eq 0) {
        Write-Warn 'no md5 line parsed - cannot verify the board copy'
    }

    $unverified = ($remote.Count -eq 0)
    if (-not $transferred) { Write-Err 'the board never reported DEPLOY_OK' }
    $script:deployOk = ($boardsOk -and $transferred -and (($bad -eq 0) -or $unverified))
}

function Invoke-DeployAll {
    $script:deployOk = $false
    $total = @($sel).Count

    if ($total -eq 1) {
        Use-Board $sel[0]
        Invoke-DeployOne | Out-Null
        if ($script:deployOk) { Write-Ok ('deploy ok: ' + $sel[0].Label) }
        else { Write-Err ('deploy FAILED: ' + $sel[0].Label); exit 1 }
        return
    }

    $results = @()
    $fails = 0
    $i = 0
    foreach ($t in $sel) {
        $i++
        Use-Board $t
        Write-Step ('=== deploy ' + $i + '/' + $total + ': ' + $t.Label + ' ===')
        $script:deployOk = $false
        try { Invoke-DeployOne | Out-Null } catch { Write-Err $_.Exception.Message }
        $ok = [bool]$script:deployOk
        $results += [pscustomobject]@{ Label = $t.Label; Ok = $ok }
        if (-not $ok) { $fails++ }
        Write-Host ''
    }

    Write-Step '=== deploy summary ==='
    foreach ($r in $results) {
        if ($r.Ok) { Write-Ok $r.Label } else { Write-Err $r.Label }
    }
    if ($fails -gt 0) {
        Write-Err (([string]$fails) + ' of ' + $total + ' board(s) failed')
        exit 1
    }
    Write-Ok ('all ' + $total + ' board(s) updated and verified')
}

function Invoke-Capture {
    if (-not (Test-Path $outDir)) { New-Item -ItemType Directory -Path $outDir -Force | Out-Null }
    $stamp = Get-Date -Format 'yyyyMMdd-HHmmss'
    $bin = Join-Path $outDir ($stamp + '-net.bin')
    $csv = Join-Path $outDir ($stamp + '-net.csv')

    $pcIp = Get-PcIpForBoard
    $recv = Join-Path $PSScriptRoot 'net-recv.py'
    $wait = $streamSecs + [int]$cfg.stream.recvExtraSeconds

    # cfg is zero after every power-up; without this the stream yields 0 periods.
    # Healthy means: RunActive set, LUT has a channel, cfg17 bit0 (internal veto)
    # released, and the FIFO holds records. cfg17 != 0 would be the WRONG test -
    # bit0 == 1 is "force veto", i.e. streaming stopped.
    if (-not $NoStart) {
        try {
            $h = Invoke-BoardApi -BaseUrl $baseUrl -Path '/api/status' -TimeoutSec 6
            $cfgArr = $h.cfg
            $stsArr = $h.sts
            $healthy = ($cfgArr[11] -ne 0) -and
                       ($cfgArr[18] -ne 0) -and
                       (($cfgArr[17] -band 1) -eq 0) -and
                       ($stsArr[13] -ne 0)
            if (-not $healthy) {
                Write-Step '[0/4] board not configured (cfg is zero after power-up) - running init'
                Invoke-Init
            }
        } catch {
            Write-Warn ('health check failed: ' + $_.Exception.Message)
        }
    }

    Write-Step ('[1/4] receiver on 0.0.0.0:' + $pcPort + ' -> ' + $bin)
    $log = Join-Path $env:TEMP ('tlu-recv-' + $stamp + '.log')
    $recvProc = Start-Process -FilePath 'python' `
        -ArgumentList @($recv, '--port', "$pcPort", '--out', $bin, '--seconds', "$wait") `
        -PassThru -WindowStyle Hidden `
        -RedirectStandardOutput $log -RedirectStandardError ($log + '.err')
    Start-Sleep -Seconds 2

    if (-not $NoStart) {
        Write-Step ('[2/4] starting board stream -> ' + $pcIp + ':' + $pcPort)
        $body = @{ host = $pcIp; port = $pcPort; seconds = $streamSecs; skip = $skip }
        try {
            $r = Invoke-BoardApi -BaseUrl $baseUrl -Path '/api/net/start' -Method POST -Body $body -TimeoutSec 15
            if (-not $r.ok) {
                Write-Err ('board refused: ' + $r.error)
                Stop-Process -Id $recvProc.Id -Force -ErrorAction SilentlyContinue
                return
            }
            Write-Ok ('streaming ' + $streamSecs + ' s')
        } catch {
            Write-Err ('/api/net/start failed: ' + $_.Exception.Message)
            Write-Host '  hint: run ".\pc\tlu.ps1 init" first (cfg is all zero after power-up)' -ForegroundColor DarkGray
            Stop-Process -Id $recvProc.Id -Force -ErrorAction SilentlyContinue
            return
        }
    } else {
        Write-Step '[2/4] -NoStart: waiting for a stream the board already runs'
    }

    Write-Step '[3/4] waiting for the receiver'
    $deadline = (Get-Date).AddSeconds($wait + 20)
    while ((Get-Date) -lt $deadline) {
        if ($recvProc.HasExited) { break }
        Start-Sleep -Milliseconds 500
    }
    if (-not $recvProc.HasExited) {
        Stop-Process -Id $recvProc.Id -Force -ErrorAction SilentlyContinue
        Write-Warn 'receiver still running, stopped it'
    }
    Get-Content $log -ErrorAction SilentlyContinue | Select-Object -Last 4 | ForEach-Object { Write-Host ('  ' + $_) }

    if (-not (Test-Path $bin)) { Write-Err ('no file received: ' + $bin); return }
    $size = (Get-Item $bin).Length
    Write-Ok ('received ' + (Format-MB -Bytes $size))

    if ($Decode) {
        Write-Step '[4/4] decoding locally'
        & python (Join-Path $PSScriptRoot 'decode-bin.py') $bin $csv
        if (Test-Path $csv) { Write-Ok ('csv ' + (Format-MB -Bytes (Get-Item $csv).Length)) }
    } else {
        Write-Step '[4/4] skipped decode (-Decode, or run decode later)' 'DarkGray'
    }

    Write-Host ''
    Write-Host ('bin : ' + $bin) -ForegroundColor Cyan
    if (Test-Path $csv) { Write-Host ('csv : ' + $csv) -ForegroundColor Cyan }
}

function Invoke-Init {
    # After power-up every PL cfg register is zero: the trigger chain is off and
    # the DMA ring stays empty, so a stream yields 0 periods even though sts20
    # shows the input running. board-init.py replays the console "init" button.
    $script = Join-Path $PSScriptRoot 'board-init.py'
    if (-not (Test-Path $script)) { throw ('missing ' + $script) }
    Write-Step ('configuring board ' + $boardIp + ':' + $boardPort)
    $cli = @($script, ($boardIp + ':' + $boardPort))
    if ($CheckOnly) { $cli += '--check-only' }
    & python @cli
    if ($LASTEXITCODE -ne 0) { Write-Err ('board-init exited ' + $LASTEXITCODE) }
}

function Invoke-Decode {
    if (-not $Arg1) { throw 'usage: .\pc\tlu.ps1 decode <file.bin> [out.csv]' }
    if (-not (Test-Path $Arg1)) { throw ('not found: ' + $Arg1) }
    $csv = if ($Out) { $Out } else { [IO.Path]::ChangeExtension($Arg1, '.csv') }
    & python (Join-Path $PSScriptRoot 'decode-bin.py') $Arg1 $csv
}

switch ($Action.ToLower()) {
    'doctor'  { Invoke-DoctorAll }
    'info'    { Invoke-Info }
    'serve'   { Invoke-Serve }
    'deploy'  { Invoke-DeployAll }
    'init'    { Invoke-Init }
    'capture' { Invoke-Capture }
    'decode'  { Invoke-Decode }
    default {
        Write-Host 'usage: .\pc\tlu.ps1 <doctor|info|serve|deploy|init|capture|decode> [args]'
        exit 1
    }
}
