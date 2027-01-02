# PearlOS for Windows System Tray Helper (WinForms, zero external dependencies)
Add-Type -AssemblyName System.Windows.Forms
Add-Type -AssemblyName System.Drawing

$appDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$python = @("C:\Python311\python.exe", "python.exe", "py.exe") | Where-Object { Get-Command $_ -ErrorAction SilentlyContinue } | Select-Object -First 1

$bmp = New-Object System.Drawing.Bitmap 32, 32
$g = [System.Drawing.Graphics]::FromImage($bmp)
$g.Clear([System.Drawing.Color]::FromArgb(11, 4, 24))
$pen = New-Object System.Drawing.Pen ([System.Drawing.Color]::FromArgb(255, 43, 214)), 3
$g.DrawEllipse($pen, 4, 4, 24, 24)
$brush = New-Object System.Drawing.SolidBrush ([System.Drawing.Color]::FromArgb(0, 240, 255))
$g.FillEllipse($brush, 11, 11, 10, 10)
$g.Dispose()
$icon = [System.Drawing.Icon]::FromHandle($bmp.GetHicon())

$tray = New-Object System.Windows.Forms.NotifyIcon
$tray.Icon = $icon
$tray.Text = "PearlOS for Windows (3DBRICK)"
$tray.Visible = $true

$menu = New-Object System.Windows.Forms.ContextMenuStrip

$openConsole = {
    if ($python) {
        Start-Process -FilePath $python -ArgumentList "`"$appDir\pearl_console.py`""
    } else {
        Start-Process "http://127.0.0.1:8080"
    }
}

$miConsole = $menu.Items.Add("Open Neon Console")
$miConsole.Add_Click($openConsole)

$miWeb = $menu.Items.Add("Open Local Neon Web UI")
$miWeb.Add_Click({ Start-Process "http://127.0.0.1:8080" })

$miDash = $menu.Items.Add("Open Pearl Rigs Dashboard")
$miDash.Add_Click({ Start-Process "https://pearl-rigs-jeff.netlify.app" })

$menu.Items.Add("-") | Out-Null

$miPause = $menu.Items.Add("Pause Mining")
$miPause.Add_Click({
    try { Invoke-RestMethod -Uri "http://127.0.0.1:8080/api/gpu-sharing" -Method Post -ContentType "application/json" -Body '{"manual_pause":true}' | Out-Null } catch {}
})

$miResume = $menu.Items.Add("Resume Mining")
$miResume.Add_Click({
    try { Invoke-RestMethod -Uri "http://127.0.0.1:8080/api/gpu-sharing" -Method Post -ContentType "application/json" -Body '{"manual_pause":false}' | Out-Null } catch {}
})

$menu.Items.Add("-") | Out-Null

$miExit = $menu.Items.Add("Exit Tray")
$miExit.Add_Click({
    $tray.Visible = $false
    [System.Windows.Forms.Application]::Exit()
})

$tray.ContextMenuStrip = $menu
$tray.Add_DoubleClick($openConsole)

[System.Windows.Forms.Application]::Run()
