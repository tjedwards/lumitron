<#
.SYNOPSIS
  Quit the running Lumitron app cleanly, optionally rebuild it, and start dist\Lumitron\Lumitron.exe again.

.DESCRIPTION
  Quits through the app's local HTTP port (POST /quit with header "X-Lumitron: quit"), the same clean shutdown
  as the tray's Quit, then waits for the process that owned the port to exit.

  .\packaging\windows\restart-dev.ps1              # quit + start
  .\packaging\windows\restart-dev.ps1 -Rebuild     # quit + PyInstaller build + start
  .\packaging\windows\restart-dev.ps1 -NoStart     # quit only
#>
param(
    [switch]$Rebuild,
    [switch]$NoStart,
    [int]$Port = 49152,
    [int]$TimeoutSec = 30
)
$ErrorActionPreference = 'Stop'
$hostDir = (Resolve-Path (Join-Path $PSScriptRoot '..\..')).Path
$exe = Join-Path $hostDir 'dist\Lumitron\Lumitron.exe'

$listener = Get-NetTCPConnection -LocalAddress 127.0.0.1 -LocalPort $Port -State Listen -ErrorAction SilentlyContinue |
    Select-Object -First 1
if ($listener) {
    $appPid = $listener.OwningProcess
    Write-Host "Quitting Lumitron (pid $appPid)..."
    Invoke-RestMethod -Method Post -Uri "http://127.0.0.1:$Port/quit" -Headers @{ 'X-Lumitron' = 'quit' } | Out-Null
    try {
        Wait-Process -Id $appPid -Timeout $TimeoutSec -ErrorAction Stop
    } catch [System.TimeoutException] {
        throw "Lumitron (pid $appPid) did not exit within $TimeoutSec s"
    } catch {
        if (Get-Process -Id $appPid -ErrorAction SilentlyContinue) { throw }
    }
    Write-Host 'Lumitron quit.'
} else {
    Write-Host "Lumitron is not running (nothing listens on 127.0.0.1:$Port)."
}

if ($Rebuild) {
    # Windows still open from the old build (the Manager, a selector) keep its files locked.
    $left = Get-Process Lumitron -ErrorAction SilentlyContinue | Where-Object { $_.Path -eq $exe }
    if ($left) { throw "Still running from dist (close them first): pid $($left.Id -join ', ')" }
    Push-Location $hostDir
    try {
        uv run --no-sync pyinstaller --noconfirm --clean --distpath dist --workpath build packaging/windows/lumitron.spec
        if ($LASTEXITCODE -ne 0) { throw "PyInstaller failed (exit $LASTEXITCODE)" }
    } finally { Pop-Location }
}

if (-not $NoStart) {
    # Through Explorer, not Start-Process: a child of this shell inherits its job object, and a tool that runs
    # this script in a job (Claude's shells and terminal tabs) kills the app with the job, without a log line.
    Start-Process explorer.exe -ArgumentList "`"$exe`""
    $deadline = (Get-Date).AddSeconds(20)
    do {
        Start-Sleep -Milliseconds 250
        $listener = Get-NetTCPConnection -LocalAddress 127.0.0.1 -LocalPort $Port -State Listen -ErrorAction SilentlyContinue |
            Select-Object -First 1
    } until ($listener -or (Get-Date) -gt $deadline)
    if (-not $listener) { throw "Started $exe, but nothing listens on 127.0.0.1:$Port after 20 s" }
    Write-Host "Started $exe (pid $($listener.OwningProcess))"
}
