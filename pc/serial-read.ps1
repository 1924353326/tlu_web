param(
    [string]$Port = "COM7",
    [string]$Cmd  = "",
    [int]$WaitMs  = 1500,
    [int]$Baud    = 115200
)
$ErrorActionPreference = "Continue"
$sp = New-Object System.IO.Ports.SerialPort
$sp.PortName = $Port
$sp.BaudRate = $Baud
$sp.Parity   = [System.IO.Ports.Parity]::None
$sp.DataBits = 8
$sp.StopBits = [System.IO.Ports.StopBits]::One
$sp.ReadTimeout = 300
$sp.NewLine = "`r"
try { $sp.Open() } catch { Write-Output "OPEN_FAIL $($_.Exception.Message)"; exit 1 }
Start-Sleep -Milliseconds 250
$sb = New-Object System.Text.StringBuilder

function Drain([int]$ms) {
    $sw = [Diagnostics.Stopwatch]::StartNew()
    while ($sw.ElapsedMilliseconds -lt $ms) {
        try { $c = $sp.ReadExisting(); if ($c) { [void]$sb.Append($c) } }
        catch { }
        Start-Sleep -Milliseconds 40
    }
}

# 1) drain whatever is already in the buffer
Drain 600

# 2) send a bare CR to probe
$sp.Write("`r")
Drain $WaitMs

# 3) send the command
if ($Cmd -ne "") {
    Start-Sleep -Milliseconds 200
    [void]$sb.Clear()
    $sp.Write($Cmd + "`r")
    Drain $WaitMs
}

$sp.Close()
$out = $sb.ToString()
# strip ANSI escapes and blank lines
$out = $out -replace "`e\[[0-9;?]*[a-zA-Z]", ""
Write-Output "===== $Port ====="
Write-Output $out
