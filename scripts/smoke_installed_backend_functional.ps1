[CmdletBinding()]
param()

$ErrorActionPreference = "Stop"
$repoRoot = (Resolve-Path -LiteralPath (Join-Path $PSScriptRoot "..")).Path
$install = Get-ItemProperty -LiteralPath `
    "HKCU:\Software\Microsoft\Windows\CurrentVersion\Uninstall\MediaCrawler Desktop"
$installRoot = $install.InstallLocation.Trim('"')
$backendPath = Join-Path $installRoot "backend.exe"
$dataRoot = Join-Path $env:LOCALAPPDATA "com.mediacrawler.desktop\data"
$tokenBytes = [byte[]]::new(32)
$random = [System.Security.Cryptography.RandomNumberGenerator]::Create()
try {
    $random.GetBytes($tokenBytes)
} finally {
    $random.Dispose()
}
$token = [BitConverter]::ToString($tokenBytes).Replace("-", "").ToLowerInvariant()
$headers = @{ Authorization = "Bearer $token" }
$baseUrl = "http://127.0.0.1:8765"
$stdout = Join-Path $repoRoot "build\installed-backend-stdout.log"
$stderr = Join-Path $repoRoot "build\installed-backend-stderr.log"

function Get-Task([string]$TaskId) {
    Invoke-RestMethod -Uri "$baseUrl/api/tasks/$TaskId" -Headers $headers -TimeoutSec 3
}

function Wait-TaskStatus([string]$TaskId, [string[]]$Statuses, [int]$Seconds) {
    $deadline = [DateTime]::UtcNow.AddSeconds($Seconds)
    do {
        $task = Get-Task $TaskId
        if ($task.status -in $Statuses) {
            return $task
        }
        if ($task.status -in @("completed", "failed", "cancelled")) {
            throw "Task $TaskId stopped at $($task.status): $($task.errorCode) $($task.errorMessage)"
        }
        Start-Sleep -Milliseconds 100
    } while ([DateTime]::UtcNow -lt $deadline)
    throw "Task $TaskId did not reach $($Statuses -join ', '); last status: $($task.status)."
}

function Wait-TaskLogMarker([string]$TaskId, [string[]]$Markers, [int]$Seconds) {
    $deadline = [DateTime]::UtcNow.AddSeconds($Seconds)
    do {
        $task = Get-Task $TaskId
        $logs = Invoke-RestMethod -Uri "$baseUrl/api/tasks/$TaskId/logs" -Headers $headers -TimeoutSec 3
        $text = @($logs.lines) -join "`n"
        if (@($Markers | Where-Object { $text.Contains($_) }).Count -gt 0) {
            return $task
        }
        if ($task.status -in @("completed", "failed", "cancelled")) {
            throw "Task $TaskId stopped before client initialization at $($task.status): $($task.errorCode) $($task.errorMessage)"
        }
        Start-Sleep -Milliseconds 100
    } while ([DateTime]::UtcNow -lt $deadline)
    throw "Task $TaskId did not initialize the Kuaishou client."
}

if (-not (Test-Path -LiteralPath $backendPath -PathType Leaf)) {
    throw "Installed backend not found: $backendPath"
}
$probe = [System.Net.Sockets.TcpClient]::new()
try {
    if ($probe.ConnectAsync("127.0.0.1", 8765).Wait(300)) {
        throw "Port 8765 is already in use."
    }
} finally {
    $probe.Dispose()
}

$browserPidsBefore = @(Get-Process chrome, msedge -ErrorAction SilentlyContinue | Select-Object -ExpandProperty Id)
$environment = @{
    MEDIACRAWLER_API_HOST = "127.0.0.1"
    MEDIACRAWLER_API_PORT = "8765"
    MEDIACRAWLER_API_TOKEN = $token
    MEDIACRAWLER_RUNTIME_MODE = "packaged"
    MEDIACRAWLER_DATA_ROOT = $dataRoot
    MEDIACRAWLER_RESULTS_ROOT = Join-Path $dataRoot "results"
    MEDIACRAWLER_CRAWLER_WORK_ROOT = Join-Path $dataRoot "browser_profiles"
    MEDIACRAWLER_ENGINE_ROOT = Join-Path $installRoot "engine"
    MEDIACRAWLER_CRAWLER_EXECUTABLE = $backendPath
    PYTHONUTF8 = "1"
    PYTHONDONTWRITEBYTECODE = "1"
    PATH = "$env:SystemRoot\System32;$env:SystemRoot"
}
$saved = @{}
foreach ($name in $environment.Keys) {
    $saved[$name] = [Environment]::GetEnvironmentVariable($name, "Process")
    [Environment]::SetEnvironmentVariable($name, $environment[$name], "Process")
}
$backend = $null
try {
    $backend = Start-Process -FilePath $backendPath -WorkingDirectory $installRoot -PassThru `
        -WindowStyle Hidden -RedirectStandardOutput $stdout -RedirectStandardError $stderr
} finally {
    foreach ($name in $environment.Keys) {
        [Environment]::SetEnvironmentVariable($name, $saved[$name], "Process")
    }
}

try {
    $deadline = [DateTime]::UtcNow.AddSeconds(30)
    $health = $null
    do {
        if ($backend.HasExited) {
            throw "Installed backend exited early with code $($backend.ExitCode)."
        }
        try {
            $health = Invoke-RestMethod -Uri "$baseUrl/api/health" -TimeoutSec 1
        } catch {
            Start-Sleep -Milliseconds 100
        }
    } while (-not $health -and [DateTime]::UtcNow -lt $deadline)
    if (-not $health) {
        throw "Installed backend health check timed out."
    }

    $accounts = @(Invoke-RestMethod -Uri "$baseUrl/api/accounts" -Headers $headers -TimeoutSec 3)
    foreach ($platform in @("xhs", "bili")) {
        if ($platform -notin $accounts.platform) {
            throw "Account status missing platform: $platform"
        }
    }
    $accountSummary = for ($index = 0; $index -lt @($accounts.platform).Count; $index++) {
        "$(@($accounts.platform)[$index]):$(@($accounts.status)[$index])"
    }
    $diagnostics = Invoke-RestMethod -Uri "$baseUrl/api/diagnostics" -Headers $headers -TimeoutSec 5
    $checks = @{}
    foreach ($check in $diagnostics.checks) {
        $checks[$check.id] = $check
    }
    foreach ($expected in @{ development = "PACKAGED"; sidecar = "SIDECAR_READY"; engine = "ENGINE_OK" }.GetEnumerator()) {
        if ($checks[$expected.Key].code -ne $expected.Value) {
            throw "Doctor check $($expected.Key) was $($checks[$expected.Key].code)."
        }
    }

    $request = @{ platform = "xhs"; crawlerType = "search"; input = "phase12.4-smoke"; maxItems = 1 }
    $taskA = Invoke-RestMethod -Method Post -Uri "$baseUrl/api/tasks" -Headers $headers `
        -ContentType "application/json" -Body ($request | ConvertTo-Json) -TimeoutSec 3
    $taskB = Invoke-RestMethod -Method Post -Uri "$baseUrl/api/tasks" -Headers $headers `
        -ContentType "application/json" -Body ($request | ConvertTo-Json) -TimeoutSec 3
    Invoke-RestMethod -Method Post -Uri "$baseUrl/api/tasks/$($taskA.id)/start" -Headers $headers -TimeoutSec 3 | Out-Null
    Invoke-RestMethod -Method Post -Uri "$baseUrl/api/tasks/$($taskB.id)/start" -Headers $headers -TimeoutSec 3 | Out-Null
    $queueObserved = (Get-Task $taskB.id).status -eq "queued"
    if (-not $queueObserved) {
        throw "Second task was not queued."
    }
    Wait-TaskStatus $taskA.id @("starting", "waiting_login", "running") 30 | Out-Null
    Invoke-RestMethod -Method Post -Uri "$baseUrl/api/tasks/$($taskA.id)/stop" -Headers $headers -TimeoutSec 5 | Out-Null
    $taskA = Wait-TaskStatus $taskA.id @("cancelled") 30
    Wait-TaskStatus $taskB.id @("starting", "waiting_login", "running") 30 | Out-Null
    Invoke-RestMethod -Method Post -Uri "$baseUrl/api/tasks/$($taskB.id)/stop" -Headers $headers -TimeoutSec 5 | Out-Null
    $taskB = Wait-TaskStatus $taskB.id @("cancelled") 30

    $ksRequest = @{ platform = "ks"; crawlerType = "search"; input = "packaged-kuaishou-smoke"; maxItems = 20 }
    $ksTask = Invoke-RestMethod -Method Post -Uri "$baseUrl/api/tasks" -Headers $headers `
        -ContentType "application/json" -Body ($ksRequest | ConvertTo-Json) -TimeoutSec 3
    Invoke-RestMethod -Method Post -Uri "$baseUrl/api/tasks/$($ksTask.id)/start" -Headers $headers -TimeoutSec 3 | Out-Null
    $ksTask = Wait-TaskLogMarker $ksTask.id @(
        "Pong kuaishou failed",
        "waiting for scan code login",
        "Login state result",
        "Login successful"
    ) 60
    if ($ksTask.status -ne "completed") {
        Invoke-RestMethod -Method Post -Uri "$baseUrl/api/tasks/$($ksTask.id)/stop" -Headers $headers -TimeoutSec 5 | Out-Null
        $ksTask = Wait-TaskStatus $ksTask.id @("cancelled") 30
    }
    $results = @(Invoke-RestMethod -Uri "$baseUrl/api/results" -Headers $headers -TimeoutSec 5)
    Invoke-RestMethod -Method Post -Uri "$baseUrl/api/shutdown" -Headers $headers -TimeoutSec 3 | Out-Null
    if (-not $backend.WaitForExit(15000)) {
        throw "Installed backend graceful shutdown timed out."
    }
    $backend.WaitForExit()
    $backend.Refresh()
    Start-Sleep -Milliseconds 800

    $ownedBackendCount = @(Get-CimInstance Win32_Process -Filter "Name='backend.exe'" | Where-Object {
        $_.ExecutablePath -like "$installRoot*"
    }).Count
    $ownedBrowserCount = @(Get-CimInstance Win32_Process | Where-Object {
        $_.Name -match '^(chrome|msedge)\.exe$' -and $_.CommandLine -like "*$dataRoot*browser_profiles*"
    }).Count
    $unrelatedBrowsersAlive = @($browserPidsBefore | Where-Object { Get-Process -Id $_ -ErrorAction SilentlyContinue }).Count
    $probe = [System.Net.Sockets.TcpClient]::new()
    try {
        $portReleased = -not $probe.ConnectAsync("127.0.0.1", 8765).Wait(400)
    } finally {
        $probe.Dispose()
    }

    [pscustomobject]@{
        Health = $health.status
        Accounts = $accountSummary -join ","
        Doctor = "PACKAGED,SIDECAR_READY,ENGINE_OK"
        QueueObserved = $queueObserved
        TaskA = $taskA.status
        TaskB = $taskB.status
        Kuaishou = $ksTask.status
        ResultsVisible = $results.Count
        BackendCount = $ownedBackendCount
        OwnedBrowserCount = $ownedBrowserCount
        UnrelatedBrowsersBefore = $browserPidsBefore.Count
        UnrelatedBrowsersAlive = $unrelatedBrowsersAlive
        Port8765Released = $portReleased
    } | ConvertTo-Json -Compress

    if ($ownedBackendCount -or $ownedBrowserCount -or -not $portReleased -or
        $unrelatedBrowsersAlive -ne $browserPidsBefore.Count) {
        throw "Installed functional smoke process cleanup failed."
    }
} finally {
    if ($backend -and -not $backend.HasExited) {
        Stop-Process -Id $backend.Id -Force -ErrorAction SilentlyContinue
    }
}
