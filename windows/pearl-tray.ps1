# PearlOS for Windows System Tray Helper (WinForms, zero external dependencies)
param([string]$PearlVersion = "")
Add-Type -AssemblyName System.Windows.Forms
Add-Type -AssemblyName System.Drawing
[System.Windows.Forms.Application]::EnableVisualStyles()

$appDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$self = $MyInvocation.MyCommand.Path
$dataDir = if ($env:PEARL_DATA_DIR) { $env:PEARL_DATA_DIR } else { Join-Path $env:ProgramData "PearlOS" }
$python = @("C:\Python311\python.exe", "python.exe", "py.exe") | Where-Object { Get-Command $_ -ErrorAction SilentlyContinue } | Select-Object -First 1
$settingsDir = Join-Path $env:LOCALAPPDATA "PearlOS"
$settingsPath = Join-Path $settingsDir "tray.json"
New-Item -ItemType Directory -Path $settingsDir -Force -ErrorAction SilentlyContinue | Out-Null
$trayLog = Join-Path $settingsDir "tray.log"

function Write-TrayLog([string]$message) {
    try {
        if ((Test-Path -LiteralPath $trayLog) -and (Get-Item -LiteralPath $trayLog).Length -gt 262144) {
            Set-Content -LiteralPath $trayLog -Value "" -Encoding UTF8
        }
        Add-Content -LiteralPath $trayLog -Value ("{0} {1}" -f (Get-Date -Format "yyyy-MM-dd HH:mm:ss"), $message) -Encoding UTF8
    } catch {}
}

$script:version = ""
try {
    $line = Select-String -LiteralPath (Join-Path $appDir "pearl_common.py") -Pattern '^VERSION\s*=\s*"([^"]+)"' | Select-Object -First 1
    if ($line) { $script:version = $line.Matches[0].Groups[1].Value }
} catch {}

$session = [System.Diagnostics.Process]::GetCurrentProcess().SessionId
$created = $false
$mutex = New-Object System.Threading.Mutex($false, "Local\PearlOSTray", [ref]$created)
$ownsMutex = $false

# Replace the previous tray in this same desktop session, including manually launched copies.
$existing = @()
try {
    $existing = @(Get-CimInstance Win32_Process -Filter "Name='powershell.exe' OR Name='pwsh.exe'" -ErrorAction Stop |
        Where-Object {
            $_.ProcessId -ne $PID -and $_.SessionId -eq $session -and
            [string]$_.CommandLine -match '(?i)[-/]File\s+"?[^"\r\n]*pearl-tray\.ps1'
        })
} catch { Write-TrayLog "Could not inspect existing tray: $($_.Exception.Message)" }

$marker = Join-Path $settingsDir ("tray-session-$session.json")
$current = $null
try { $current = Get-Content -LiteralPath $marker -Raw -ErrorAction Stop | ConvertFrom-Json } catch {}
$duplicate = $false
foreach ($p in $existing) {
    if ($current -and [int]$current.pid -eq [int]$p.ProcessId -and [string]$current.version -eq $script:version) {
        $duplicate = $true
    }
}
if ($duplicate) {
    Write-TrayLog "Tray is already running in session $session"
    $mutex.Dispose()
    exit 0
}

foreach ($p in $existing) {
    try {
        Stop-Process -Id $p.ProcessId -Force -ErrorAction Stop
        Wait-Process -Id $p.ProcessId -Timeout 5 -ErrorAction SilentlyContinue
        Write-TrayLog "Replaced previous tray pid=$($p.ProcessId)"
    } catch { Write-TrayLog "Could not replace tray pid=$($p.ProcessId): $($_.Exception.Message)" }
}
try { $ownsMutex = $mutex.WaitOne(3000) } catch [System.Threading.AbandonedMutexException] { $ownsMutex = $true }
if (-not $ownsMutex) { $mutex.Dispose(); exit 0 }

try {
    @{ pid = $PID; version = $script:version } | ConvertTo-Json -Compress | Set-Content -LiteralPath $marker -Encoding UTF8
} catch {}

Add-Type -TypeDefinition @"
using System;
using System.Runtime.InteropServices;
public static class PearlNative {
    [DllImport("user32.dll")]
    public static extern bool DestroyIcon(IntPtr handle);
    [DllImport("shell32.dll", CharSet = CharSet.Unicode)]
    public static extern int SetCurrentProcessExplicitAppUserModelID(string id);
}
"@

function New-StatusIcon([System.Drawing.Color]$color) {
    $bmp = New-Object System.Drawing.Bitmap 32, 32
    $g = [System.Drawing.Graphics]::FromImage($bmp)
    $g.SmoothingMode = [System.Drawing.Drawing2D.SmoothingMode]::AntiAlias
    $g.Clear([System.Drawing.Color]::Transparent)
    $brush = New-Object System.Drawing.SolidBrush $color
    $pen = New-Object System.Drawing.Pen ([System.Drawing.Color]::FromArgb(1, 229, 255)), 2
    $g.FillEllipse($brush, 3, 3, 26, 26)
    $g.DrawEllipse($pen, 3, 3, 26, 26)
    $font = New-Object System.Drawing.Font("Arial", 15, [System.Drawing.FontStyle]::Bold, [System.Drawing.GraphicsUnit]::Pixel)
    $format = New-Object System.Drawing.StringFormat
    $format.Alignment = [System.Drawing.StringAlignment]::Center
    $format.LineAlignment = [System.Drawing.StringAlignment]::Center
    $rect = New-Object System.Drawing.RectangleF 2, 2, 28, 28
    $g.DrawString("V", $font, [System.Drawing.Brushes]::Black, $rect, $format)
    $handle = $bmp.GetHicon()
    $temp = [System.Drawing.Icon]::FromHandle($handle)
    $result = $temp.Clone()
    $temp.Dispose()
    [PearlNative]::DestroyIcon($handle) | Out-Null
    $format.Dispose(); $font.Dispose(); $pen.Dispose(); $brush.Dispose(); $g.Dispose(); $bmp.Dispose()
    return [System.Drawing.Icon]$result
}

$colors = @{
    mining  = [System.Drawing.Color]::FromArgb(40, 220, 110)
    ai      = [System.Drawing.Color]::FromArgb(255, 190, 40)
    paused  = [System.Drawing.Color]::FromArgb(255, 145, 40)
    safety = [System.Drawing.Color]::FromArgb(255, 55, 90)
    stopped = [System.Drawing.Color]::FromArgb(245, 75, 90)
    offline = [System.Drawing.Color]::FromArgb(145, 145, 160)
}
$icons = @{}
foreach ($key in @($colors.Keys)) { $icons[$key] = New-StatusIcon $colors[$key] }

$tray = New-Object System.Windows.Forms.NotifyIcon
$tray.Icon = $icons["offline"]
$tray.Text = "VaporwaveOS for Windows (3DBRICK)"
$tray.Visible = $true
$menu = New-Object System.Windows.Forms.ContextMenuStrip

$appId = "PearlOS.Windows"
$notificationsReady = $false
try {
    $key = "HKCU:\Software\Classes\AppUserModelId\$appId"
    if (-not (Test-Path $key)) { New-Item -Path $key -Force | Out-Null }
    Set-ItemProperty -Path $key -Name DisplayName -Value "VaporwaveOS for Windows"
    [PearlNative]::SetCurrentProcessExplicitAppUserModelID($appId) | Out-Null
    [Windows.UI.Notifications.ToastNotificationManager, Windows.UI.Notifications, ContentType = WindowsRuntime] | Out-Null
    [Windows.Data.Xml.Dom.XmlDocument, Windows.Data.Xml.Dom.XmlDocument, ContentType = WindowsRuntime] | Out-Null
    $notificationsReady = $true
} catch { Write-TrayLog "Windows toast initialization failed: $($_.Exception.Message)" }

function Show-PearlToast([string]$title, [string]$message) {
    try {
        if (-not $notificationsReady) { throw "Toast API unavailable" }
        $t = [System.Security.SecurityElement]::Escape($title)
        $m = [System.Security.SecurityElement]::Escape($message)
        $xml = New-Object Windows.Data.Xml.Dom.XmlDocument
        $xml.LoadXml("<toast><visual><binding template='ToastGeneric'><text>$t</text><text>$m</text></binding></visual></toast>")
        $toast = New-Object Windows.UI.Notifications.ToastNotification $xml
        [Windows.UI.Notifications.ToastNotificationManager]::CreateToastNotifier($appId).Show($toast)
        Write-TrayLog "toast: $title - $message"
    } catch {
        Write-TrayLog "toast fallback: $($_.Exception.Message)"
        try { $tray.ShowBalloonTip(5000, $title, $message, [System.Windows.Forms.ToolTipIcon]::Info) } catch {}
    }
}

$miStatus = $menu.Items.Add("VaporwaveOS: connecting...")
$miStatus.Enabled = $false
$menu.Items.Add("-") | Out-Null

$openConsole = {
    if ($python) {
        Start-Process -FilePath $python -ArgumentList ('"' + (Join-Path $appDir "pearl_console.py") + '"')
    } else {
        Start-Process "http://127.0.0.1:8080"
    }
}
$miConsole = $menu.Items.Add("Open Neon Console")
$miConsole.Add_Click($openConsole)
$miWeb = $menu.Items.Add("Open Local Neon Web UI")
$miWeb.Add_Click({ Start-Process "http://127.0.0.1:8080" })
$miDash = $menu.Items.Add("Open VaporwaveOS Dashboard")
$miDash.Add_Click({ Start-Process "https://pearl-rigs-jeff.netlify.app" })
$menu.Items.Add("-") | Out-Null

$script:stats = $null
$script:state = ""
$script:notified = ""
$script:pending = ""
$script:pendingCount = 0
$script:busy = $false
$script:widgetWanted = $false

function Send-PearlCommand([string]$path, [hashtable]$body, [switch]$Authenticated, [int]$Timeout = 10) {
    try {
        $params = @{
            Uri = "http://127.0.0.1:8080$path"
            Method = "Post"
            ContentType = "application/json"
            Body = ($body | ConvertTo-Json -Compress)
            TimeoutSec = $Timeout
            UseBasicParsing = $true
            ErrorAction = "Stop"
        }
        if ($Authenticated) {
            $token = (Get-Content -LiteralPath (Join-Path $dataDir "ai-handoff.token") -Raw -ErrorAction Stop).Trim()
            $params.Headers = @{ Authorization = "Bearer $token" }
        }
        $result = Invoke-RestMethod @params
        return $result
    } catch {
        $message = $_.Exception.Message
        try {
            $response = $_.Exception.Response
            if ($response) {
                $reader = New-Object System.IO.StreamReader($response.GetResponseStream())
                $raw = $reader.ReadToEnd()
                $reader.Dispose()
                if ($raw) {
                    $parsed = $raw | ConvertFrom-Json
                    if ($parsed.error) { $message = [string]$parsed.error }
                }
            }
        } catch {}
        Write-TrayLog "command $path failed: $message"
        Show-PearlToast "VaporwaveOS command failed" $message
        return $null
    }
}

$miForce = New-Object System.Windows.Forms.ToolStripMenuItem("Force Mining")
$miForce.CheckOnClick = $false
$miForce.Add_Click({
    $enable = -not ($script:stats -and $script:stats.force_mining)
    $miForce.Enabled = $false
    try {
        $r = Send-PearlCommand "/api/force-mining" @{ enabled = [bool]$enable } -Authenticated -Timeout 120
        if ($r) {
            $miForce.Checked = [bool]$r.force_mining
            Write-TrayLog "Force Mining set to $([bool]$r.force_mining)"
        }
    } finally { $miForce.Enabled = $true }
    Update-PearlStatus
})
[void]$menu.Items.Add($miForce)

$miPause = $menu.Items.Add("Pause Mining")
$miPause.Add_Click({
    Send-PearlCommand "/api/gpu-sharing" @{ manual_pause = $true } | Out-Null
    Update-PearlStatus
})
$miResume = $menu.Items.Add("Resume Mining")
$miResume.Add_Click({
    Send-PearlCommand "/api/gpu-sharing" @{ manual_pause = $false } | Out-Null
    Update-PearlStatus
})
$menu.Items.Add("-") | Out-Null

$widget = New-Object System.Windows.Forms.Form
$widget.Text = "VaporwaveOS hashrate"
$widget.FormBorderStyle = [System.Windows.Forms.FormBorderStyle]::None
$widget.StartPosition = [System.Windows.Forms.FormStartPosition]::Manual
$widget.Size = New-Object System.Drawing.Size 230, 76
$widget.TopMost = $true
$widget.ShowInTaskbar = $false
$widget.BackColor = [System.Drawing.Color]::FromArgb(11, 4, 24)
$widget.ForeColor = [System.Drawing.Color]::White
$area = [System.Windows.Forms.Screen]::PrimaryScreen.WorkingArea
$widget.Location = New-Object System.Drawing.Point (($area.Right - $widget.Width - 16)), ($area.Top + 16)

$widgetRate = New-Object System.Windows.Forms.Label
$widgetRate.Location = New-Object System.Drawing.Point 10, 6
$widgetRate.Size = New-Object System.Drawing.Size 210, 36
$widgetRate.Font = New-Object System.Drawing.Font("Segoe UI", 18, [System.Drawing.FontStyle]::Bold)
$widgetRate.Text = "-- TH/s"
$widgetDetail = New-Object System.Windows.Forms.Label
$widgetDetail.Location = New-Object System.Drawing.Point 12, 45
$widgetDetail.Size = New-Object System.Drawing.Size 210, 23
$widgetDetail.Font = New-Object System.Drawing.Font("Segoe UI", 9)
$widgetDetail.Text = "Connecting..."
$widget.Controls.Add($widgetRate)
$widget.Controls.Add($widgetDetail)

$script:dragging = $false
$script:dragStart = New-Object System.Drawing.Point 0, 0
$mouseDown = {
    param($sender, $e)
    if ($e.Button -eq [System.Windows.Forms.MouseButtons]::Left) {
        $script:dragging = $true
        $script:dragStart = [System.Windows.Forms.Cursor]::Position
    }
}
$mouseMove = {
    if ($script:dragging) {
        $now = [System.Windows.Forms.Cursor]::Position
        $widget.Left += $now.X - $script:dragStart.X
        $widget.Top += $now.Y - $script:dragStart.Y
        $script:dragStart = $now
    }
}
$mouseUp = { if ($script:dragging) { $script:dragging = $false; Save-TraySettings } }
foreach ($control in @($widget, $widgetRate, $widgetDetail)) {
    $control.Add_MouseDown($mouseDown)
    $control.Add_MouseMove($mouseMove)
    $control.Add_MouseUp($mouseUp)
    $control.ContextMenuStrip = $menu
}
$widget.Add_Paint({
    param($sender, $e)
    $color = [System.Drawing.Color]::Gray
    if ($colors.ContainsKey($script:state)) { $color = $colors[$script:state] }
    $pen = New-Object System.Drawing.Pen $color, 2
    $e.Graphics.DrawRectangle($pen, 1, 1, ($widget.ClientSize.Width - 3), ($widget.ClientSize.Height - 3))
    $pen.Dispose()
})

function Save-TraySettings {
    try {
        @{ widget = [bool]$script:widgetWanted; x = $widget.Left; y = $widget.Top } |
            ConvertTo-Json -Compress | Set-Content -LiteralPath $settingsPath -Encoding UTF8 -ErrorAction Stop
    } catch { Write-TrayLog "Could not save tray settings: $($_.Exception.Message)" }
}

$miWidget = New-Object System.Windows.Forms.ToolStripMenuItem("Show hashrate widget")
function Set-Widget([bool]$show) {
    $script:widgetWanted = $show
    $miWidget.Checked = $show
    if ($show) {
        $widget.Show()
        $widget.TopMost = $true
        $widget.BringToFront()
    } else { $widget.Hide() }
}
$miWidget.Add_Click({
    Set-Widget (-not $script:widgetWanted)
    Save-TraySettings
    Write-TrayLog "widget visible=$script:widgetWanted"
})
[void]$menu.Items.Add($miWidget)
try {
    $saved = Get-Content -LiteralPath $settingsPath -Raw -ErrorAction Stop | ConvertFrom-Json
    if ($null -ne $saved.x -and $null -ne $saved.y) {
        $point = New-Object System.Drawing.Rectangle ([int]$saved.x), ([int]$saved.y), 230, 76
        foreach ($screen in [System.Windows.Forms.Screen]::AllScreens) {
            if ($screen.WorkingArea.IntersectsWith($point)) {
                $widget.Location = New-Object System.Drawing.Point ([int]$saved.x), ([int]$saved.y)
                break
            }
        }
    }
    if ($saved.widget) { Set-Widget $true }
} catch {}
$widget.Add_FormClosing({
    param($sender, $e)
    if (-not $script:closing -and $e.CloseReason -eq [System.Windows.Forms.CloseReason]::UserClosing) {
        $e.Cancel = $true
        Set-Widget $false
        Save-TraySettings
    }
})

function Number-Value($value) {
    try {
        if ($null -eq $value -or "$value" -eq "") { return 0.0 }
        return [double]::Parse([string]$value, [System.Globalization.CultureInfo]::InvariantCulture)
    } catch { return 0.0 }
}

function Update-PearlStatus {
    if ($script:busy) { return }
    $script:busy = $true
    try {
        $s = Invoke-RestMethod -Uri "http://127.0.0.1:8080/api/stats" -TimeoutSec 5 -UseBasicParsing -ErrorAction Stop
        $script:stats = $s
        $reason = [string]$s.pause_reason
        $watchdog = $null
        if ($s.safety -and $s.safety.watchdog) { $watchdog = $s.safety.watchdog }
        if ($watchdog -and $watchdog.stopped -and $s.handoff_mode -ne "ai") {
            $next = "safety"
        } elseif ($s.mining_paused) {
            if ($s.handoff_mode -eq "ai" -or $reason -match '(?i)AI|Strata|model') { $next = "ai" }
            else { $next = "paused" }
        } elseif ($s.miner_service -eq "active" -and ((Number-Value $s.total_hashrate) -gt 0)) {
            $next = "mining"
        } elseif ($s.miner_service -eq "active") {
            # Allow a newly started miner to initialize before announcing a state change.
            $next = if ($script:state -eq "mining") { "mining" } else { "starting" }
        } else { $next = "stopped" }

        $rate = (Number-Value $s.total_hashrate) / 1000000000000
        $power = 0.0
        $temp = $null
        foreach ($gpu in @($s.gpus)) {
            if ($gpu) {
                if ($gpu.PSObject.Properties["power"]) { $power += Number-Value $gpu.power }
                if ($null -eq $temp -and $gpu.PSObject.Properties["temp"]) { $temp = Number-Value $gpu.temp }
            }
        }
        $labels = @{
            mining = "Mining"
            starting = "Starting miner"
            ai = "Paused for AI"
            safety = "Stopped for GPU safety"
            paused = "Mining paused"
            stopped = "Mining stopped"
        }
        $label = $labels[$next]
        $forced = [bool]$s.force_mining
        if ($forced) { $label += " (forced)" }
        $rateText = "{0:N1} TH/s" -f $rate
        $detail = $label
        if ($s.gpus) { $detail += " | {0:N0} W" -f $power }
        if ($null -ne $temp) { $detail += " | {0:N0} C" -f $temp }
        $iconState = if ($next -eq "starting") { "offline" } else { $next }
        $miForce.Checked = $forced
        $miPause.Enabled = -not $forced

        if ($next -ne "starting") {
            if ($script:pending -eq $next) { $script:pendingCount++ }
            else { $script:pending = $next; $script:pendingCount = 1 }
            $needed = if ($next -eq "stopped") { 3 } else { 1 }
            if ($watchdog -and $watchdog.stopped) {
                $safetyId = if ($watchdog.last_event) { [string]$watchdog.last_event.id } else { [string]$watchdog.reason }
                if ($script:safetyNotified -ne $safetyId) {
                    Show-PearlToast "VaporwaveOS: mining stopped for GPU safety" ([string]$watchdog.message)
                    $script:safetyNotified = $safetyId
                }
            }
            if ($script:pendingCount -ge $needed -and $script:notified -ne $next) {
                switch ($next) {
                    "mining" { Show-PearlToast "VaporwaveOS: mining started" ("3DBRICK is mining at $rateText, {0:N0} W." -f $power) }
                    "ai" { Show-PearlToast "VaporwaveOS: mining paused for AI" $(if ($reason) { $reason } else { "The GPU is now available to local AI." }) }
                    "safety" { }
                    "paused" { Show-PearlToast "VaporwaveOS: mining stopped" $(if ($reason) { "Mining paused: $reason" } else { "Mining was paused." }) }
                    "stopped" { Show-PearlToast "VaporwaveOS: mining stopped" "3DBRICK is no longer mining." }
                }
                $script:notified = $next
            }
        }
    } catch {
        $next = "offline"
        $iconState = "offline"
        $rateText = "-- TH/s"
        $detail = "VaporwaveOS agent unavailable"
        $script:pending = "offline"
        $script:pendingCount = 0
    } finally {
        $script:busy = $false
    }
    if ($script:state -ne $next) {
        Write-TrayLog "state: $next"
        $script:state = $next
    }
    $tray.Icon = $icons[$iconState]
    $tip = "VaporwaveOS: $rateText - $detail"
    if ($tip.Length -gt 63) { $tip = $tip.Substring(0, 63) }
    $tray.Text = $tip
    $miStatus.Text = "$rateText - $detail"
    $widgetRate.Text = $rateText
    $widgetRate.ForeColor = $colors[$iconState]
    $widgetDetail.Text = $detail
    if ($widget.Visible) {
        $widget.Invalidate()
        if (-not $widget.TopMost) { $widget.TopMost = $true }
    }
}

$menu.Items.Add("-") | Out-Null
$context = New-Object System.Windows.Forms.ApplicationContext
$timer = New-Object System.Windows.Forms.Timer
$timer.Interval = 3000
$timer.Add_Tick({
    try { Update-PearlStatus } catch { Write-TrayLog "status update failed: $($_.Exception.Message)" }
})

$script:closing = $false
$miExit = $menu.Items.Add("Exit Tray")
$miExit.Add_Click({
    $script:closing = $true
    $timer.Stop()
    $tray.Visible = $false
    $context.ExitThread()
})
$tray.ContextMenuStrip = $menu
$tray.Add_DoubleClick($openConsole)

try {
    Write-TrayLog "started tray pid=$PID session=$session version=$script:version"
    Update-PearlStatus
    $timer.Start()
    [System.Windows.Forms.Application]::Run($context)
} finally {
    $script:closing = $true
    $timer.Stop()
    $timer.Dispose()
    $tray.Visible = $false
    $tray.Dispose()
    $widget.Dispose()
    foreach ($i in $icons.Values) { $i.Dispose() }
    try {
        $m = Get-Content -LiteralPath $marker -Raw -ErrorAction Stop | ConvertFrom-Json
        if ([int]$m.pid -eq $PID) { Remove-Item -LiteralPath $marker -Force -ErrorAction SilentlyContinue }
    } catch {}
    if ($ownsMutex) { $mutex.ReleaseMutex() }
    $mutex.Dispose()
}
