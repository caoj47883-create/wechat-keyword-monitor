$ErrorActionPreference = 'Continue'
$root = $PSScriptRoot
$script = Join-Path $root 'monitor.py'
$killed = @()

Get-CimInstance Win32_Process -Filter "Name='pythonw.exe' OR Name='python.exe'" |
    Where-Object { $_.CommandLine -and $_.CommandLine.Contains($script) } |
    ForEach-Object {
        try {
            Stop-Process -Id $_.ProcessId -Force -ErrorAction Stop
            $killed += $_.ProcessId
        } catch { }
    }

if ($killed.Count -gt 0) {
    Write-Host ("已停止提醒程序，PID: " + ($killed -join ',')) -ForegroundColor Green
} else {
    Write-Host '提醒程序当前没有运行。' -ForegroundColor Yellow
}
Start-Sleep -Seconds 1
