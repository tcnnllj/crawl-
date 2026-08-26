[CmdletBinding()]
param(
    [string]$PortableRoot = ""
)

$ErrorActionPreference = "Stop"
$repoRoot = (Resolve-Path -LiteralPath (Join-Path $PSScriptRoot "..")).Path
$portableRoot = if ($PortableRoot) {
    (Resolve-Path -LiteralPath $PortableRoot).Path
} else {
    (Resolve-Path -LiteralPath (Join-Path $repoRoot "dist\desktop")).Path
}
$appPath = Join-Path $portableRoot "mediacrawler-desktop.exe"
if (-not (Test-Path -LiteralPath $appPath -PathType Leaf)) {
    throw "Portable Tauri executable not found: $appPath"
}

$originalPath = $env:PATH
$app = $null
$backendPid = $null
try {
    $env:PATH = "$env:SystemRoot\System32;$env:SystemRoot"
    $probe = [System.Net.Sockets.TcpClient]::new()
    try {
        if ($probe.ConnectAsync("127.0.0.1", 8765).Wait(200)) {
            throw "Port 8765 is already in use."
        }
    } finally {
        $probe.Dispose()
    }

    $app = Start-Process -FilePath $appPath -WorkingDirectory $portableRoot -PassThru -WindowStyle Hidden
    $deadline = [DateTime]::UtcNow.AddSeconds(30)
    $health = $null
    do {
        if ($app.HasExited) {
            throw "Tauri exited early with code $($app.ExitCode)."
        }
        try {
            $health = Invoke-RestMethod -Uri "http://127.0.0.1:8765/api/health" -TimeoutSec 1
        } catch {
            Start-Sleep -Milliseconds 100
        }
    } while (-not $health -and [DateTime]::UtcNow -lt $deadline)
    if (-not $health) {
        throw "Backend health check timed out."
    }

    $dataRoot = Join-Path $env:LOCALAPPDATA "com.mediacrawler.desktop\data"
    $required = @("app.db", "tasks", "exports", "logs", "browser_profiles", "results")
    foreach ($name in $required) {
        if (-not (Test-Path -LiteralPath (Join-Path $dataRoot $name))) {
            throw "Missing AppLocalData path: $name"
        }
    }

    $backend = @(Get-CimInstance Win32_Process -Filter "Name='backend.exe'" | Where-Object ParentProcessId -eq $app.Id)
    if ($backend.Count -ne 1) {
        throw "Expected one owned backend, found $($backend.Count)."
    }
    $backendPid = [int]$backend[0].ProcessId

    if (-not $app.CloseMainWindow()) {
        throw "Tauri main window did not accept a close request."
    }
    if (-not $app.WaitForExit(15000)) {
        throw "Tauri graceful close timed out."
    }
    Start-Sleep -Milliseconds 500

    $backendAlive = [bool](Get-Process -Id $backendPid -ErrorAction SilentlyContinue)
    $probe = [System.Net.Sockets.TcpClient]::new()
    try {
        $portReleased = -not $probe.ConnectAsync("127.0.0.1", 8765).Wait(300)
    } finally {
        $probe.Dispose()
    }
    [pscustomobject]@{
        HealthService = $health.service
        TauriExitCode = $app.ExitCode
        BackendPid = $backendPid
        BackendAlive = $backendAlive
        Port8765Released = $portReleased
        DataRoot = $dataRoot
        RequiredPaths = $required -join ", "
    } | ConvertTo-Json -Compress
    if ($backendAlive -or -not $portReleased) {
        throw "Owned process cleanup failed."
    }
} finally {
    $env:PATH = $originalPath
    if ($app -and -not $app.HasExited) {
        Stop-Process -Id $app.Id -Force -ErrorAction SilentlyContinue
    }
    if ($backendPid -and (Get-Process -Id $backendPid -ErrorAction SilentlyContinue)) {
        Stop-Process -Id $backendPid -Force -ErrorAction SilentlyContinue
    }
}
