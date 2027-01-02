param(
    [Parameter(Position = 0)]
    [ValidateSet("status", "mine", "ai")]
    [string]$Action = "status"
)

$ErrorActionPreference = "Stop"
try {
    $dataDir = if ($env:PEARL_DATA_DIR) { $env:PEARL_DATA_DIR } else { Join-Path $env:ProgramData "PearlOS" }
    $token = (Get-Content -LiteralPath (Join-Path $dataDir "ai-handoff.token") -Raw).Trim()
    $port = 8080
    if ($env:PEARL_LOCAL_PORT) { $port = [int]$env:PEARL_LOCAL_PORT }
    $base = "http://127.0.0.1:$port/api/ai-handoff"
    $headers = @{ Authorization = "Bearer $token" }
    $method = if ($Action -eq "status") { "GET" } else { "POST" }
    $clientLaunch = $false

    if ($Action -eq "ai") {
        try {
            $svc = New-Object -ComObject Schedule.Service
            $svc.Connect()
            $scheduled = $svc.GetFolder([string][char]92).GetTask("StrataGlimmerServe")
            $owner = [string]$scheduled.Definition.Principal.UserId
            if ($owner -notlike "S-1-*") {
                $owner = (New-Object System.Security.Principal.NTAccount($owner)).Translate([System.Security.Principal.SecurityIdentifier]).Value
            }
            $identity = [System.Security.Principal.WindowsIdentity]::GetCurrent()
            if ($identity.User.Value -eq $owner) {
                $clientLaunch = $true
                $headers["X-Pearl-Client-Launch"] = "1"
            }
        } catch {
            [Console]::Error.WriteLine("pearl-ai: could not check task owner; using agent handoff: $($_.Exception.Message)")
        }
    }

    $params = @{
        Uri = "$base/$Action"
        Method = $method
        Headers = $headers
        TimeoutSec = $(if ($Action -eq "status") { 15 } else { 360 })
        UseBasicParsing = $true
    }
    $result = Invoke-RestMethod @params

    if ($Action -eq "ai" -and $result.force_mining) {
        throw "Force Mining is enabled; Strata was not started"
    }

    if ($clientLaunch -and $result.prepared) {
        $readParams = @{
            Uri = "$base/status"
            Method = "GET"
            Headers = @{ Authorization = "Bearer $token" }
            TimeoutSec = 15
            UseBasicParsing = $true
        }
        $deadline = (Get-Date).AddSeconds(300)
        $state = Invoke-RestMethod @readParams
        if ($state.mode -ne "ai" -or $state.mining) {
            throw "AI handoff was interrupted; Strata was not started by the CLI"
        }
        $existingControllers = @(Get-CimInstance Win32_Process -Filter "Name='python.exe'" -ErrorAction SilentlyContinue |
            Where-Object { $_.CommandLine -match '(?i)strata\.py.*\b(launch|serve|server)\b' })
        $existingEngines = @(Get-Process -Name "strata-glimmer" -ErrorAction SilentlyContinue)
        if (-not $state.model_serving -and ($existingControllers.Count -gt 0 -or $existingEngines.Count -gt 0)) {
            [Console]::Error.WriteLine("pearl-ai: Strata is already starting; waiting for it")
        } elseif (-not $state.model_serving) {
            $started = $false
            try {
                if (-not $scheduled.Enabled) {
                    Enable-ScheduledTask -TaskName "StrataGlimmerServe" -TaskPath ([string][char]92) -ErrorAction Stop | Out-Null
                }
                Start-ScheduledTask -TaskName "StrataGlimmerServe" -TaskPath ([string][char]92) -ErrorAction Stop
                [Console]::Error.WriteLine("pearl-ai: started StrataGlimmerServe as task owner $env:USERNAME")
                $started = $true
            } catch {
                [Console]::Error.WriteLine("pearl-ai: Start-ScheduledTask failed: $($_.Exception.Message); running the existing launcher as $env:USERNAME")
                $actionDef = $scheduled.Definition.Actions.Item(1)
                Start-Process -FilePath ([string]$actionDef.Path) -ArgumentList ([string]$actionDef.Arguments) -WindowStyle Hidden | Out-Null
                $started = $true
            }
        }

        $launchedAt = Get-Date
        $retried = $false
        while ($true) {
            $state = Invoke-RestMethod @readParams
            if ($state.mode -ne "ai") {
                throw "AI handoff was interrupted by another mode change"
            }
            if ($state.model_serving) {
                $state | Add-Member -NotePropertyName ready -NotePropertyValue $true -Force
                $result = $state
                break
            }
            if ((Get-Date) -ge $deadline) {
                throw "Strata did not become ready within 300 seconds; AI mode remains selected"
            }
            if (-not $retried -and ((Get-Date) - $launchedAt).TotalSeconds -ge 60) {
                $retried = $true
                $loading = @(Get-Process -Name "strata-glimmer" -ErrorAction SilentlyContinue)
                $controllers = @(Get-CimInstance Win32_Process -Filter "Name='python.exe'" -ErrorAction SilentlyContinue |
                    Where-Object { $_.CommandLine -match '(?i)strata\.py.*\b(launch|serve|server)\b' })
                if ($loading.Count -eq 0 -and $controllers.Count -eq 0) {
                    [Console]::Error.WriteLine("pearl-ai: Strata has not started; running the existing launcher directly as $env:USERNAME")
                    $actionDef = $scheduled.Definition.Actions.Item(1)
                    Start-Process -FilePath ([string]$actionDef.Path) -ArgumentList ([string]$actionDef.Arguments) -WindowStyle Hidden | Out-Null
                }
            }
            Start-Sleep -Seconds 2
        }
    }
    $result | ConvertTo-Json -Depth 5
    exit 0
} catch {
    $message = $_.Exception.Message
    $response = $_.Exception.Response
    if ($response) {
        try {
            $reader = New-Object System.IO.StreamReader($response.GetResponseStream())
            $body = $reader.ReadToEnd()
            if ($body) { $message = $body }
        } catch {}
    }
    [Console]::Error.WriteLine("pearl-ai: $message")
    exit 1
}
