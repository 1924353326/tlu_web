param(
    [string]$Port = "COM11",
    [int]$Baud = 115200,
    [string]$Cmd = "",
    [int]$WaitMs = 1500,
    [switch]$Login,
    [string]$User = "root",
    [string]$Pass = "root"
)

$sp = New-Object System.IO.Ports.SerialPort($Port, $Baud, [System.IO.Ports.Parity]::None, 8, [System.IO.Ports.StopBits]::One)
$sp.ReadTimeout = 300
$sp.WriteTimeout = 2000
$sp.NewLine = "`r"
$sp.DtrEnable = $true
$sp.RtsEnable = $true

function Read-All([int]$ms) {
    $sb = New-Object System.Text.StringBuilder
    $end = (Get-Date).AddMilliseconds($ms)
    while ((Get-Date) -lt $end) {
        try {
            $chunk = $sp.ReadExisting()
            if ($chunk) { [void]$sb.Append($chunk) }
        } catch { }
        Start-Sleep -Milliseconds 50
    }
    return $sb.ToString()
}

try {
    $sp.Open()
    Start-Sleep -Milliseconds 300
    $banner = Read-All 400

    # send a bare CR first to see if a prompt appears
    $sp.Write("`r")
    Start-Sleep -Milliseconds 500
    $probe = Read-All 800

    $out = New-Object System.Text.StringBuilder
    [void]$out.Append($banner).Append($probe)

    if ($probe -match "login:") {
        $sp.Write("$User`r"); Start-Sleep -Milliseconds 700
        [void]$out.Append((Read-All 500))
        $sp.Write("$Pass`r"); Start-Sleep -Milliseconds 900
        [void]$out.Append((Read-All 800))
    }

    if ($Cmd) {
        foreach ($line in $Cmd -split "`r?`n") {
            if (-not $line.Trim()) { continue }
            $sp.Write("$line`r")
            Start-Sleep -Milliseconds 250
            [void]$out.Append((Read-All $WaitMs))
        }
    }

    Write-Output "=====OUTPUT====="
    Write-Output $out.ToString()
} finally {
    if ($sp.IsOpen) { $sp.Close() }
    $sp.Dispose()
}
