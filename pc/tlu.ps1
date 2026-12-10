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
    [string]$BoardIp = ''
)

. (Join-Path $PSScriptRoot '_tlu-common.ps1')

$root = Get-TluRoot
$cfg = Get-TluConfig

$boardIp    = if ($BoardIp) { $BoardIp } else { $cfg.board.ip }
$boardPort  = [int]$cfg.board.webPort
$serialPort = if ($ComPort) { $ComPort } else { $cfg.board.serialPort }
$serialBaud = [int]$cfg.board.serialBaud
$pcPort     = if ($Port) { $Port } else { [int]$cfg.pc.netPort }
$streamSecs = if ($Seconds) { $Seconds } else { [int]$cfg.stream.seconds }
$skip       = [int]$cfg.stream.skip

$outDir = if ($Out) { $Out } else { Join-Path $root $cfg.pc.outDir }

$baseUrl = 'http://' + $boardIp + ':' + $boardPort

function Get-PcIpForBoard {
    if ($HostIp) { return $HostIp }
    if ($cfg.pc.ip -and $cfg.pc.ip -ne 'auto') { return $cfg.pc.ip }
    $auto = Get-LocalIpToward -TargetIp $boardIp -Port $boardPort
    if ($auto) { return $auto }
    return ($(Get-AllLocalIpv4) | Select-Object -First 1)
}

function Invoke-Doctor {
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

    Write-Step ('--- 3. board ' + $boardIp + ':' + $boardPort + ' ---')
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
            $h = $null
            try { $h = Invoke-BoardApi -BaseUrl $baseUrl -Path '/api/hw' -TimeoutSec 6 } catch { }
            if ($h -and $h.has_module) { Write-Ok 'tlu_dma_cyclic loaded' }
        } catch {
            Write-Warn ('board answered but /api/net failed: ' + $_.Exception.Message)
        }
    } else {
        Write-Err 'unreachable (check cable, board IP, and that tlu-web is running)'
    }

    Write-Step '--- 4. serial ---'
    $ports = Get-ComPorts
    Write-Host ('  ports: ' + (($ports -join ', '))) -ForegroundColor DarkGray
    if (Test-ComPort -Name $serialPort) {
        Write-Ok ($serialPort + ' present (configured)')
    } else {
        Write-Warn ($serialPort + ' not found; edit config.json -> board.serialPort')
    }

    Write-Step '--- 5. files ---'
    foreach ($p in @('board\index.html', 'board\tlu_web.py', 'board\tlu_hw.py', 'board\tlu_regmap.py', 'board\tlu_wr.py', 'board\regmap-tlu.json', 'board\regmap-wr.json')) {
        $f = Join-Path $root $p
        if (Test-Path $f) { Write-Ok $p } else { Write-Err ('missing ' + $p) }
    }
}

function Invoke-Info {
    Write-Host ('root      : ' + $root)
    Write-Host ('config    : ' + (Join-Path $root 'config.json'))
    Write-Host ('board     : ' + $boardIp + ':' + $boardPort)
    Write-Host ('serial    : ' + $serialPort + ' @' + $serialBaud)
    Write-Host ('pc ip     : ' + (Get-PcIpForBoard))
    Write-Host ('net port  : ' + $pcPort)
    Write-Host ('out dir   : ' + $outDir)
    Write-Host ('stream    : ' + $streamSecs + ' s, skip=' + $skip)
}

function Invoke-Serve {
    $p = if ($WebPort) { $WebPort } else { 8080 }
    $script = Join-Path $root 'board\tlu_web.py'
    Write-Step ('serving ' + $Bind + ':' + $p + ' in sim mode (no hardware)')
    Write-Host ('  open http://' + $Bind + ':' + $p + '/') -ForegroundColor DarkGray
    & python $script --sim -b $Bind -p $p
}

function Invoke-Deploy {
    # Push board\ payload to /opt/tlu-web and restart the service.
    # Preferred path: scp over ssh (password auth via askpass).
    # Fallback: the serial console, which needs board.serialPort to exist.
    $boardDir = Join-Path $root 'board'
    $files = @('index.html', 'tlu_web.py', 'tlu_hw.py', 'tlu_regmap.py', 'tlu_wr.py', 'regmap-tlu.json', 'regmap-wr.json')
    foreach ($f in $files) {
        if (-not (Test-Path (Join-Path $boardDir $f))) { throw ('missing board\' + $f) }
    }

    $hasSsh = Test-BoardSsh -Ip $boardIp -User $cfg.board.sshUser -Password $cfg.board.sshPass
    if ($hasSsh) {
        Write-Step '[1/4] uploading the web app over scp'
        foreach ($f in $files) {
            Send-BoardFile -Ip $boardIp -LocalPath (Join-Path $boardDir $f) `
                -RemotePath ('/tmp/' + $f + '.new') `
                -User $cfg.board.sshUser -Password $cfg.board.sshPass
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
            -User $cfg.board.sshUser -Password $cfg.board.sshPass -TimeoutSec 180
        $outTxt -split "`n" | Where-Object { $_ -match 'DEPLOY_OK|EMPTY|^[0-9a-f]{32}|DEPLOY_DONE' } |
            ForEach-Object { Write-Host ('  ' + $_.Trim()) }
        if ($outTxt -notmatch 'DEPLOY_OK') { Write-Err 'deploy did not report DEPLOY_OK' }

        Write-Step '[3/4] uploading board-side helper scripts'
        # net-send.py / rate-probe.py live under /home/root/ps-tlu, not /opt/tlu-web.
        $aux = @(
            @{ Local = 'net-send.py';   Remote = '/home/root/ps-tlu/net-send.py' },
            @{ Local = 'rate-probe.py'; Remote = '/home/root/ps-tlu/rate-probe.py' },
            @{ Local = 'tlu-dma-probe'; Remote = '/home/root/ps-tlu/dma_sg_mode/tlu-dma-probe' }
        )
        foreach ($a in $aux) {
            $lp = Join-Path $boardDir $a.Local
            if (-not (Test-Path $lp)) { Write-Warn ('missing board\' + $a.Local); continue }
            try {
                Send-BoardFile -Ip $boardIp -LocalPath $lp -RemotePath ($a.Remote + '.new') `
                    -User $cfg.board.sshUser -Password $cfg.board.sshPass
                Invoke-BoardSsh -Ip $boardIp -Command ('mv -f ' + $a.Remote + '.new ' + $a.Remote + ' && chmod 755 ' + $a.Remote + ' && echo AUX_OK ' + $a.Local) `
                    -User $cfg.board.sshUser -Password $cfg.board.sshPass -TimeoutSec 60 | Out-Null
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
    if (Test-BoardReachable -Ip $boardIp -Port $boardPort) {
        $m = Invoke-BoardApi -BaseUrl $baseUrl -Path '/api/meta' -TimeoutSec 8
        Write-Ok ('board answering, meta version = ' + $m.version)
    } else {
        Write-Err 'board did not come back after restart'
    }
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
    'doctor'  { Invoke-Doctor }
    'info'    { Invoke-Info }
    'serve'   { Invoke-Serve }
    'deploy'  { Invoke-Deploy }
    'init'    { Invoke-Init }
    'capture' { Invoke-Capture }
    'decode'  { Invoke-Decode }
    default {
        Write-Host 'usage: .\pc\tlu.ps1 <doctor|info|serve|deploy|init|capture|decode> [args]'
        exit 1
    }
}
