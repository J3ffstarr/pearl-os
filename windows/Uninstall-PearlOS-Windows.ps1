<#
.SYNOPSIS
  Clean uninstaller for PearlOS for Windows.
.PARAMETER PurgeConfig
  Also remove C:\ProgramData\PearlOS\pearl.conf and logs/state.
#>
param(
    [switch]$PurgeConfig
)

$ErrorActionPreference = "SilentlyContinue"

$isAdmin = ([Security.Principal.WindowsPrincipal][Security.Principal.WindowsIdentity]::GetCurrent()).IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)
if (-not $isAdmin) {
    $argList = "-NoProfile -ExecutionPolicy Bypass -File `"$PSCommandPath`""
    if ($PurgeConfig) { $argList += " -PurgeConfig" }
    Start-Process powershell.exe -Verb RunAs -ArgumentList $argList
    exit 0
}

Write-Host "=== Uninstalling PearlOS for Windows ===" -ForegroundColor Yellow
Stop-ScheduledTask -TaskName "PearlOSWindowsAgent"
Stop-ScheduledTask -TaskName "PearlOSTray"
Unregister-ScheduledTask -TaskName "PearlOSWindowsAgent" -Confirm:$false
Unregister-ScheduledTask -TaskName "PearlOSTray" -Confirm:$false
Remove-ItemProperty -Path 'HKLM:\Software\Microsoft\Windows\CurrentVersion\Run' -Name 'PearlOSTray' -ErrorAction SilentlyContinue
Unregister-ScheduledTask -TaskName "PearlOSStrataFallback" -Confirm:$false

Get-Process -Name "SRBMiner-MULTI" | Stop-Process -Force
Get-CimInstance Win32_Process | Where-Object { $_.CommandLine -like "*pearl_service.py*" -or $_.CommandLine -like "*pearl-tray.ps1*" } | ForEach-Object {
    Stop-Process -Id $_.ProcessId -Force
}

# Restore the Strata automatic-start task if a mining handoff disabled it.
try {
    $runtime = Get-Content (Join-Path $env:ProgramData 'PearlOS/state/runtime-state.json') -Raw -ErrorAction Stop | ConvertFrom-Json
    if ($runtime.handoff_mode -eq "mine") {
        Enable-ScheduledTask -TaskName StrataGlimmerServe -ErrorAction SilentlyContinue | Out-Null
        Start-ScheduledTask -TaskName StrataGlimmerServe -ErrorAction SilentlyContinue | Out-Null
    }
} catch {}

# Restore driver fan control if PearlOS still controls the fans
$fanScript = Join-Path $env:ProgramData "PearlOS/app/pearl_fan.py"
if ((Test-Path $fanScript) -and (Test-Path "C:/Python311/python.exe")) {
    Start-Sleep -Seconds 1
    & "C:/Python311/python.exe" $fanScript --restore
}

# Reset GPU clocks back to stock
if (Get-Command nvidia-smi -ErrorAction SilentlyContinue) {
    & nvidia-smi -rgc | Out-Null
    & nvidia-smi -rmc | Out-Null
}

$desktop = [Environment]::GetFolderPath("CommonDesktopDirectory")
Remove-Item (Join-Path $desktop "PearlOS Neon Console.lnk") -Force

if ($PurgeConfig) {
    Remove-Item "C:\ProgramData\PearlOS" -Recurse -Force
    Write-Host "Removed C:\ProgramData\PearlOS completely." -ForegroundColor Green
} else {
    Remove-Item "C:\ProgramData\PearlOS\app" -Recurse -Force
    Write-Host "Removed app files (kept C:\ProgramData\PearlOS\pearl.conf)." -ForegroundColor Green
}
