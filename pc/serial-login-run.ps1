param(
    [string]$Port = "COM9",
    [int]$Baud = 115200,
    [string]$CmdFile = "",
    [int]$MaxWaitSec = 60,
    [int]$WaitMs = 2000
)
$ErrorActionPreference = "Continue"
$sp = New-Object System.IO.Ports.SerialPort
$sp.PortName = $Port; $sp.BaudRate = $Baud
$sp.Parity = [System.IO.Ports.Parity]::None; $sp.DataBits = 8
$sp.StopBits = [System.IO.Ports.StopBits]::One
$sp.ReadTimeout = 300; $sp.WriteTimeout = 3000; $sp.NewLine = "`r"
try { $sp.Open() } catch { "OPEN_FAIL $($_.Exception.Message)"; exit 1 }
Start-Sleep -Milliseconds 300

$buf = New-Object System.Text.StringBuilder
function Pump([int]$ms) {
    $end = (Get-Date).AddMilliseconds($ms)
    while ((Get-Date) -lt $end) {
        try { $c = $sp.ReadExisting(); if ($c) { [void]$buf.Append($c) } } catch { }
        Start-Sleep -Milliseconds 30
    }
}

# send a CR first, wait for login: or a shell prompt
$logged = $false
$deadline = (Get-Date).AddSeconds($MaxWaitSec)
while ((Get-Date) -lt $deadline) {
    $sp.Write("`r"); Pump 800
    $t = $buf.ToString()
    if ($t -match "#\s*$") { $logged = $true; break }
    if ($t -match "login:\s*$") {
        $sp.Write("root`r"); Pump 1200
        if ($buf.ToString() -match "[Pp]assword:") { $sp.Write("root`r"); Pump 1500 }
        $sp.Write("`r"); Pump 900
        if ($buf.ToString() -match "#\s*$") { $logged = $true; break }
        [void]$buf.Clear()
    }
}
if (-not $logged) { "LOGIN_FAIL"; $buf.ToString() | Select-Object -Last 1; $sp.Close(); exit 1 }
[void]$buf.Clear()

if ($CmdFile -ne "") {
    $lines = ([IO.File]::ReadAllText($CmdFile)) -replace "`r`n","`n" -split "`n"
    foreach ($line in $lines) {
        $sp.Write("$line`r"); Pump $WaitMs
    }
}
$sp.Close()
$out = $buf.ToString() -replace "`e\[[0-9;?]*[a-zA-Z]", ""
"=====OUTPUT====="
$out
