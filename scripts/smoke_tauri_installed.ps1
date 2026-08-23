[CmdletBinding()]
param()

$ErrorActionPreference = "Stop"
$repoRoot = (Resolve-Path -LiteralPath (Join-Path $PSScriptRoot "..")).Path
$install = Get-ItemProperty -LiteralPath `
    "HKCU:\Software\Microsoft\Windows\CurrentVersion\Uninstall\MediaCrawler Desktop"
$installRoot = $install.InstallLocation.Trim('"')
$appPath = Join-Path $installRoot "mediacrawler-desktop.exe"
$dataRoot = Join-Path $env:LOCALAPPDATA "com.mediacrawler.desktop\data"
$marker = Join-Path $dataRoot "phase12_4-uninstall-retention.marker"
$before = Join-Path $repoRoot "build\installer-installed-tree-before.txt"
$after = Join-Path $repoRoot "build\installer-installed-tree-after.txt"

function Write-InstallTree([string]$Path) {
    Get-ChildItem -LiteralPath $installRoot -Recurse -File | Sort-Object FullName | ForEach-Object {
        $relative = $_.FullName.Substring($installRoot.Length + 1).Replace('\', '/')
        "$relative`0$($_.Length)`0$($_.LastWriteTimeUtc.ToString('O'))"
    } | Set-Content -LiteralPath $Path -Encoding utf8
}

if (-not (Test-Path -LiteralPath $appPath -PathType Leaf)) {
    throw "Installed Desktop executable not found: $appPath"
}
Write-InstallTree $before
[System.IO.File]::WriteAllText($marker, "Phase 12.4 uninstall retention marker", [System.Text.Encoding]::UTF8)

$originalPath = $env:PATH
$app = $null
$backendPid = $null
try {
    $env:PATH = "$env:SystemRoot\System32;$env:SystemRoot"
    $app = Start-Process -FilePath $appPath -WorkingDirectory $installRoot -PassThru -WindowStyle Hidden
    $deadline = [DateTime]::UtcNow.AddSeconds(45)
    $health = $null
    do {
        if ($app.HasExited) {
            throw "Installed Desktop exited early with code $($app.ExitCode)."
        }
        try {
            $health = Invoke-RestMethod -Uri "http://127.0.0.1:8765/api/health" -TimeoutSec 1
        } catch {
            Start-Sleep -Milliseconds 100
        }
    } while (-not $health -and [DateTime]::UtcNow -lt $deadline)
    if (-not $health) {
        throw "Installed backend health check timed out."
    }

    $backend = @(Get-CimInstance Win32_Process -Filter "Name='backend.exe'" | Where-Object {
        $_.ParentProcessId -eq $app.Id -and $_.ExecutablePath -like "$installRoot*"
    })
    if ($backend.Count -ne 1) {
        throw "Expected one installed owned backend, found $($backend.Count)."
    }
    $backendPid = [int]$backend[0].ProcessId

    foreach ($name in @("app.db", "tasks", "exports", "logs", "browser_profiles", "results")) {
        if (-not (Test-Path -LiteralPath (Join-Path $dataRoot $name))) {
            throw "Missing AppLocalData path: $name"
        }
    }

    if (-not $app.CloseMainWindow()) {
        throw "Installed Desktop did not accept a close request."
    }
    if (-not $app.WaitForExit(20000)) {
        throw "Installed Desktop graceful close timed out."
    }
    Start-Sleep -Milliseconds 800

    $backendAlive = [bool](Get-Process -Id $backendPid -ErrorAction SilentlyContinue)
    $crawlerCount = @(Get-CimInstance Win32_Process -Filter "Name='backend.exe'" | Where-Object {
        $_.CommandLine -match '\bcrawler\b' -and $_.ExecutablePath -like "$installRoot*"
    }).Count
    $ownedBrowserCount = @(Get-CimInstance Win32_Process | Where-Object {
        $_.Name -match '^(chrome|msedge)\.exe$' -and $_.CommandLine -like "*$dataRoot*browser_profiles*"
    }).Count
    $probe = [System.Net.Sockets.TcpClient]::new()
    try {
        $portReleased = -not $probe.ConnectAsync("127.0.0.1", 8765).Wait(400)
    } finally {
        $probe.Dispose()
    }

    Write-InstallTree $after
    $treeChanges = (Compare-Object (Get-Content -LiteralPath $before) (Get-Content -LiteralPath $after)).Count
    [pscustomobject]@{
        Health = $health.status
        Service = $health.service
        DesktopExit = $app.ExitCode
        BackendPid = $backendPid
        BackendAlive = $backendAlive
        CrawlerCount = $crawlerCount
        OwnedBrowserCount = $ownedBrowserCount
        Port8765Released = $portReleased
        DataRoot = $dataRoot
        RetentionMarker = Test-Path -LiteralPath $marker
        InstallTreeChanges = $treeChanges
    } | ConvertTo-Json -Compress

    if ($backendAlive -or $crawlerCount -or $ownedBrowserCount -or -not $portReleased -or $treeChanges) {
        throw "Installed lifecycle or immutable-resource check failed."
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
