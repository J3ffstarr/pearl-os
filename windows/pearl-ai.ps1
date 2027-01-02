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
    $url = "http://127.0.0.1:$port/api/ai-handoff/$Action"
    $method = if ($Action -eq "status") { "GET" } else { "POST" }
    $params = @{
        Uri = $url
        Method = $method
        Headers = @{ Authorization = "Bearer $token" }
        TimeoutSec = $(if ($Action -eq "status") { 15 } else { 300 })
        UseBasicParsing = $true
    }
    # PearlOS always serves its local API on the configured WEB_PORT; this CLI uses 8080 by default.
    if ($env:PEARL_LOCAL_PORT) {
        $params.Uri = "http://127.0.0.1:$($env:PEARL_LOCAL_PORT)/api/ai-handoff/$Action"
    }
    $result = Invoke-RestMethod @params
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
