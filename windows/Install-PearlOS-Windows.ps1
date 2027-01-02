<#
.SYNOPSIS
  One-click installer for PearlOS for Windows (runs at boot as SYSTEM, no sign-in needed).
.PARAMETER DashboardToken
  Optional rig token to write into C:\ProgramData\PearlOS\pearl.conf.
  If omitted, writes pearl.conf.example with CHANGE_ME_DASHBOARD_TOKEN placeholder (unless pearl.conf already exists).
#>
param(
    [string]$DashboardToken = ""
)

$ErrorActionPreference = "Stop"

# Self-elevate with one UAC Yes prompt
$isAdmin = ([Security.Principal.WindowsPrincipal][Security.Principal.WindowsIdentity]::GetCurrent()).IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)
if (-not $isAdmin) {
    $argList = "-NoProfile -ExecutionPolicy Bypass -File `"$PSCommandPath`""
    if ($DashboardToken) { $argList += " -DashboardToken `"$DashboardToken`"" }
    Start-Process powershell.exe -Verb RunAs -ArgumentList $argList
    exit 0
}

$srcDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$dataDir = "C:\ProgramData\PearlOS"
$appDir = "$dataDir\app"
$confPath = "$dataDir\pearl.conf"

Write-Host "=== Installing PearlOS for Windows ===" -ForegroundColor Magenta
New-Item -ItemType Directory -Force -Path $appDir, "$dataDir\logs", "$dataDir\state" | Out-Null

# Find Python 3 (prefer C:\Python311\python.exe as on TESTBENCH)
$python = @("C:\Python311\python.exe", "C:\Python312\python.exe", "C:\Python313\python.exe") | Where-Object { Test-Path $_ } | Select-Object -First 1
if (-not $python) {
    $cmd = Get-Command python.exe -ErrorAction SilentlyContinue
    if ($cmd) { $python = $cmd.Source }
}
if (-not $python) {
    Write-Host "Python 3 not found; attempting winget install..." -ForegroundColor Yellow
    winget install -e --id Python.Python.3.11 --silent --accept-package-agreements --accept-source-agreements
    $python = "C:\Python311\python.exe"
}
if (-not (Test-Path $python)) {
    throw "Python 3 not found. Please install Python 3.11+ and re-run."
}
Write-Host "Using Python: $python" -ForegroundColor Cyan

# Copy client files
Get-ChildItem -Path $srcDir -File | Where-Object { $_.Extension -in ".py", ".ps1", ".cmd", ".example", ".md" } | ForEach-Object {
    Copy-Item $_.FullName -Destination (Join-Path $appDir $_.Name) -Force
}

# Write pearl.conf if missing (or update DASHBOARD_TOKEN if explicitly passed)
if (-not (Test-Path $confPath)) {
    Copy-Item (Join-Path $appDir "pearl.conf.example") -Destination $confPath -Force
    Write-Host "Created config at $confPath" -ForegroundColor Green
}
if ($DashboardToken) {
    $content = Get-Content $confPath -Raw
    if ($content -match "(?m)^DASHBOARD_TOKEN=.*$") {
        $content = [regex]::Replace($content, "(?m)^DASHBOARD_TOKEN=.*$", "DASHBOARD_TOKEN=$DashboardToken")
    } else {
        $content += "`nDASHBOARD_TOKEN=$DashboardToken`n"
    }
    Set-Content -Path $confPath -Value $content -Encoding UTF8
    Write-Host "Configured DASHBOARD_TOKEN in $confPath" -ForegroundColor Green
}

# Register Scheduled Task as SYSTEM (starts at boot without Windows sign-in, matching Hermes tasks)
$taskName = "PearlOSWindowsAgent"
Unregister-ScheduledTask -TaskName $taskName -Confirm:$false -ErrorAction SilentlyContinue
$action = New-ScheduledTaskAction -Execute $python -Argument "`"$appDir\pearl_service.py`"" -WorkingDirectory $appDir
$trigger = New-ScheduledTaskTrigger -AtStartup
$principal = New-ScheduledTaskPrincipal -UserId "SYSTEM" -LogonType ServiceAccount -RunLevel Highest
$settings = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -ExecutionTimeLimit (New-TimeSpan -Days 0) -RestartCount 999 -RestartInterval (New-TimeSpan -Minutes 1) -StartWhenAvailable
Register-ScheduledTask -TaskName $taskName -Action $action -Trigger $trigger -Principal $principal -Settings $settings -Description "PearlOS for Windows mining & dashboard agent" | Out-Null

# Register Tray Helper at logon for current interactive users
$trayTask = "PearlOSTray"
Unregister-ScheduledTask -TaskName $trayTask -Confirm:$false -ErrorAction SilentlyContinue
$trayAction = New-ScheduledTaskAction -Execute "powershell.exe" -Argument "-NoProfile -WindowStyle Hidden -ExecutionPolicy Bypass -File `"$appDir\pearl-tray.ps1`""
$trayTrigger = New-ScheduledTaskTrigger -AtLogOn
$trayPrincipal = New-ScheduledTaskPrincipal -GroupId "BUILTIN\Users" -RunLevel Limited
$traySettings = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -ExecutionTimeLimit (New-TimeSpan -Days 0)
Register-ScheduledTask -TaskName $trayTask -Action $trayAction -Trigger $trayTrigger -Principal $trayPrincipal -Settings $traySettings -Description "PearlOS for Windows tray icon" | Out-Null

# Desktop shortcut for Neon Console
try {
    $desktop = [Environment]::GetFolderPath("CommonDesktopDirectory")
    $wsh = New-Object -ComObject WScript.Shell
    $lnk = $wsh.CreateShortcut((Join-Path $desktop "PearlOS Neon Console.lnk"))
    $lnk.TargetPath = $python
    $lnk.Arguments = "`"$appDir\pearl_console.py`""
    $lnk.WorkingDirectory = $appDir
    $lnk.Save()
} catch {}

# Start service now
Start-ScheduledTask -TaskName $taskName
Write-Host "PearlOSWindowsAgent installed and started!" -ForegroundColor Green
Write-Host "Local Neon UI : http://127.0.0.1:8080" -ForegroundColor Cyan
Write-Host "Config file   : $confPath" -ForegroundColor Cyan
