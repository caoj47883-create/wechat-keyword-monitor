$ErrorActionPreference = 'Stop'
$root = $PSScriptRoot
$script = Join-Path $root 'monitor.py'

$cmd = Get-Command pythonw.exe -ErrorAction SilentlyContinue
if ($cmd) {
    $exe = $cmd.Path
} else {
    $cmd = Get-Command python.exe -ErrorAction SilentlyContinue
    if (-not $cmd) {
        Write-Host '未找到 Python，请先安装 Python 3.10+ 并勾选 "Add python.exe to PATH"。' -ForegroundColor Red
        exit 1
    }
    $exe = $cmd.Path
}

$running = Get-CimInstance Win32_Process -Filter "Name='pythonw.exe' OR Name='python.exe'" |
    Where-Object { $_.CommandLine -and $_.CommandLine.Contains($script) }

if ($running) {
    Write-Host ("提醒程序已在运行，PID: " + (($running.ProcessId) -join ',')) -ForegroundColor Yellow
    Start-Sleep -Seconds 2
    return
}

Start-Process -FilePath $exe -ArgumentList ('"' + $script + '"') -WorkingDirectory $root -WindowStyle Hidden
Write-Host '提醒程序已启动，收到新消息会在右下角弹窗。' -ForegroundColor Green
Start-Sleep -Seconds 2
