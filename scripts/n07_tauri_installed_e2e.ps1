[CmdletBinding()]
param(
    [Parameter(Mandatory = $true)]
    [ValidateNotNullOrEmpty()]
    [string]$Installer,

    [Parameter(Mandatory = $true)]
    [ValidateNotNullOrEmpty()]
    [ValidatePattern("^MediaCrawler Desktop N07 [a-f0-9]{32}$")]
    [string]$ProductName,

    [Parameter(Mandatory = $true)]
    [ValidatePattern("^com\.mediacrawler\.desktop\.n07\.[a-f0-9]{32}$")]
    [string]$AppIdentifier,

    [Parameter(Mandatory = $true)]
    [ValidatePattern("^[a-f0-9]{32}$")]
    [string]$RunId,

    [Parameter(Mandatory = $true)]
    [ValidateSet("generated-config-overlay", "prebuilt-installer-metadata")]
    [string]$IdentitySource,

    [string]$ConfigOverlayPath,

    [string]$ArtifactRoot
)

<##
N07 installed-desktop E2E.

This deliberately drives authenticated product APIs from the installed Tauri
WebView.  The short-lived WebView2 CDP bridge is test-only: it never starts a
sidecar itself and never returns or records the desktop session token.
##>

Set-StrictMode -Version Latest
$ErrorActionPreference = "Stop"

$repoRoot = (Resolve-Path -LiteralPath (Join-Path $PSScriptRoot "..")).Path
$stamp = [DateTime]::UtcNow.ToString("yyyyMMddTHHmmssZ")
$artifactBase = [IO.Path]::GetFullPath((Join-Path $repoRoot "data\n07-tauri-installed"))
$artifactRoot = if ([string]::IsNullOrWhiteSpace($ArtifactRoot)) {
    Join-Path $artifactBase "$stamp-$RunId"
} else {
    [IO.Path]::GetFullPath($ArtifactRoot)
}
$artifactPath = Join-Path $artifactRoot "artifact.json"
$appDataBase = Join-Path $env:LOCALAPPDATA $AppIdentifier
$dataRoot = Join-Path $appDataBase "data"
$ownerMarkerName = ".n07-tauri-installed-e2e-owner"
$ownerMarker = Join-Path $appDataBase $ownerMarkerName
$uninstallKey = "HKCU:\Software\Microsoft\Windows\CurrentVersion\Uninstall\$ProductName"
$target = "https://www.bilibili.com/video/BV13x41117TL"
$terminalStatuses = @("completed", "failed", "cancelled")

function Require([bool]$Condition, [string]$Code) {
    if (-not $Condition) {
        throw [System.InvalidOperationException]::new($Code)
    }
}

function Get-FreePort {
    $listener = [System.Net.Sockets.TcpListener]::new([System.Net.IPAddress]::Loopback, 0)
    try {
        $listener.Start()
        return ([System.Net.IPEndPoint]$listener.LocalEndpoint).Port
    } finally {
        $listener.Stop()
    }
}

function Test-PortReleased([int]$Port) {
    $client = [System.Net.Sockets.TcpClient]::new()
    try {
        return -not $client.ConnectAsync("127.0.0.1", $Port).Wait(400)
    } finally {
        $client.Dispose()
    }
}

function Get-GitValue([string[]]$Arguments, [string]$Fallback) {
    try {
        $value = & git -C $repoRoot @Arguments 2>$null
        if ($LASTEXITCODE -eq 0 -and $value) {
            return ($value | Out-String).Trim()
        }
    } catch {
        # Evidence remains useful if git metadata is unavailable.
    }
    return $Fallback
}

function Get-WorktreeState {
    try {
        $status = @(& git -C $repoRoot status --porcelain=v1 2>$null)
        if ($LASTEXITCODE -eq 0) {
            return if ($status.Count) { "dirty" } else { "clean" }
        }
    } catch {
        # Evidence remains useful if git metadata is unavailable.
    }
    return "unknown"
}

function Set-ProcessEnvironment([hashtable]$Values, [hashtable]$Previous) {
    foreach ($name in $Values.Keys) {
        if (-not $Previous.ContainsKey($name)) {
            $Previous[$name] = [Environment]::GetEnvironmentVariable($name, "Process")
        }
        [Environment]::SetEnvironmentVariable($name, $Values[$name], "Process")
    }
}

function Restore-ProcessEnvironment([hashtable]$Previous) {
    foreach ($name in $Previous.Keys) {
        [Environment]::SetEnvironmentVariable($name, $Previous[$name], "Process")
    }
}

function Clear-PythonInheritedEnvironment([hashtable]$Previous) {
    $names = @(
        Get-ChildItem Env: | Where-Object {
            $_.Name -match "^(?:PYTHON|PYLAUNCHER|PIP_|UV_|CONDA_|VIRTUAL_ENV(?:_|$))"
        } | Select-Object -ExpandProperty Name
    )
    foreach ($name in $names) {
        if (-not $Previous.ContainsKey($name)) {
            $Previous[$name] = [Environment]::GetEnvironmentVariable($name, "Process")
        }
        [Environment]::SetEnvironmentVariable($name, $null, "Process")
    }
    return @($names | Sort-Object -Unique)
}

function Test-PathInside([string]$Root, [string]$Path) {
    $rootFull = [IO.Path]::GetFullPath($Root)
    if (-not $rootFull.EndsWith([IO.Path]::DirectorySeparatorChar)) {
        $rootFull += [IO.Path]::DirectorySeparatorChar
    }
    $pathFull = [IO.Path]::GetFullPath($Path)
    return $pathFull.StartsWith($rootFull, [StringComparison]::OrdinalIgnoreCase)
}

function Get-ManifestProperty([object]$Value, [string]$Name, [string]$Code) {
    Require ($null -ne $Value) $Code
    $property = $Value.PSObject.Properties[$Name]
    Require ($null -ne $property) $Code
    return $property.Value
}

function Require-ExactProperties([object]$Value, [string[]]$Expected, [string]$Code) {
    Require ($null -ne $Value) $Code
    $actual = @($Value.PSObject.Properties | ForEach-Object { $_.Name })
    Require ($actual.Count -eq $Expected.Count) $Code
    Require (@(Compare-Object -ReferenceObject $Expected -DifferenceObject $actual).Count -eq 0) $Code
}

function Test-NonEmptyString([object]$Value) {
    return $Value -is [string] -and -not [string]::IsNullOrWhiteSpace($Value)
}

function Test-Sha256([object]$Value) {
    return $Value -is [string] -and $Value -match "^[0-9a-f]{64}$"
}

function Test-PositiveInteger([object]$Value) {
    if ($null -eq $Value) {
        return $false
    }
    try {
        return [Convert]::ToInt64($Value, [Globalization.CultureInfo]::InvariantCulture) -gt 0
    } catch {
        return $false
    }
}

function Test-ManifestRelativePath([object]$Value) {
    return $Value -is [string] -and
        $Value -match "^[A-Za-z0-9][A-Za-z0-9._/-]*$" -and
        $Value -notmatch "(^|/)\.{1,2}(/|$)"
}

function Resolve-ManifestFile([string]$Root, [string]$RelativePath, [string]$Code) {
    Require (Test-ManifestRelativePath $RelativePath) $Code
    $candidate = [IO.Path]::GetFullPath((Join-Path $Root $RelativePath.Replace("/", "\")))
    Require (Test-PathInside $Root $candidate) $Code
    return $candidate
}

function Assert-TreeHasNoReparsePoints([string]$Root, [string]$Code) {
    try {
        $rootItem = Get-Item -LiteralPath $Root -Force -ErrorAction Stop
        Require ($rootItem.PSIsContainer) $Code
        Require (-not [bool]($rootItem.Attributes -band [IO.FileAttributes]::ReparsePoint)) $Code
        $pending = [Collections.Generic.Stack[string]]::new()
        $pending.Push([IO.Path]::GetFullPath($Root))
        while ($pending.Count -gt 0) {
            $current = $pending.Pop()
            foreach ($entry in [IO.Directory]::EnumerateFileSystemEntries($current)) {
                $attributes = [IO.File]::GetAttributes($entry)
                Require (-not [bool]($attributes -band [IO.FileAttributes]::ReparsePoint)) $Code
                if ([bool]($attributes -band [IO.FileAttributes]::Directory)) {
                    $pending.Push($entry)
                }
            }
        }
    } catch [System.InvalidOperationException] {
        throw
    } catch {
        throw [System.InvalidOperationException]::new($Code)
    }
    return $true
}

function Get-OwnedTreeFileHashes([string]$Root, [string]$Code) {
    [void](Assert-TreeHasNoReparsePoints $Root $Code)
    $rootFull = [IO.Path]::GetFullPath($Root)
    $pending = [Collections.Generic.Stack[string]]::new()
    $pending.Push($rootFull)
    $hashes = [ordered]@{}
    while ($pending.Count -gt 0) {
        $current = $pending.Pop()
        foreach ($entry in [IO.Directory]::EnumerateFileSystemEntries($current)) {
            $attributes = [IO.File]::GetAttributes($entry)
            if ([bool]($attributes -band [IO.FileAttributes]::Directory)) {
                $pending.Push($entry)
                continue
            }
            $relative = $entry.Substring($rootFull.Length).TrimStart("\").Replace("\", "/")
            Require (Test-ManifestRelativePath $relative) $Code
            Require (-not $hashes.Contains($relative)) $Code
            $hashes[$relative] = (Get-FileHash -LiteralPath $entry -Algorithm SHA256).Hash.ToLowerInvariant()
        }
    }
    return $hashes
}

function ConvertTo-CanonicalDottedVersion([string]$Version, [string]$Code) {
    Require ($Version -match "^[0-9][0-9.]{0,31}$") $Code
    return (($Version.Split(".") | ForEach-Object { [int]$_ }) -join ".")
}

function Get-InstalledBackendCandidates([string]$InstallRoot) {
    $expectedExecutable = [IO.Path]::GetFullPath((Join-Path $InstallRoot "backend.exe"))
    return @(
        Get-CimInstance Win32_Process -Filter "Name='backend.exe'" | Where-Object {
            if (-not $_.ExecutablePath) {
                return $false
            }
            try {
                return [IO.Path]::GetFullPath([string]$_.ExecutablePath).Equals(
                    $expectedExecutable, [StringComparison]::OrdinalIgnoreCase
                )
            } catch {
                return $false
            }
        }
    )
}

function Test-ProcessDescendsFrom([int]$ProcessId, [int]$AncestorPid) {
    $seen = [Collections.Generic.HashSet[int]]::new()
    $currentPid = $ProcessId
    for ($depth = 0; $depth -lt 32; $depth++) {
        if (-not $seen.Add($currentPid)) {
            return $false
        }
        $process = Get-CimInstance Win32_Process -Filter "ProcessId=$currentPid" -ErrorAction SilentlyContinue
        if ($null -eq $process) {
            return $false
        }
        $parentPid = [int]$process.ParentProcessId
        if ($parentPid -eq $AncestorPid) {
            return $true
        }
        if ($parentPid -le 0) {
            return $false
        }
        $currentPid = $parentPid
    }
    return $false
}

function Get-OwnedBackend([int]$DesktopPid, [string]$InstallRoot) {
    return @(
        Get-InstalledBackendCandidates $InstallRoot | Where-Object {
            Test-ProcessDescendsFrom ([int]$_.ProcessId) $DesktopPid
        }
    )
}

function Get-CdpTarget([System.Diagnostics.Process]$Desktop, [int]$Port) {
    $deadline = [DateTime]::UtcNow.AddSeconds(45)
    do {
        if ($Desktop.HasExited) {
            throw [System.InvalidOperationException]::new("DESKTOP_EXITED_EARLY")
        }
        try {
            $targets = @(Invoke-RestMethod -Uri "http://127.0.0.1:$Port/json/list" -TimeoutSec 1)
            $pages = @($targets | Where-Object {
                $_.type -eq "page" -and $_.webSocketDebuggerUrl
            })
            $target = $pages | Where-Object {
                $_.url -match "^(https?://tauri\\.localhost|tauri://)"
            } | Select-Object -First 1
            if (-not $target) {
                $target = $pages | Select-Object -First 1
            }
            if ($target) {
                return $target
            }
        } catch {
            # WebView2 starts asynchronously.
        }
        Start-Sleep -Milliseconds 150
    } while ([DateTime]::UtcNow -lt $deadline)
    throw [System.TimeoutException]::new("WEBVIEW2_CDP_TIMEOUT")
}

function Connect-Cdp([string]$WebSocketUrl) {
    $socket = [System.Net.WebSockets.ClientWebSocket]::new()
    $timeout = [System.Threading.CancellationTokenSource]::new([TimeSpan]::FromSeconds(20))
    try {
        $socket.Options.SetRequestHeader("Origin", "http://localhost")
        [void]$socket.ConnectAsync([Uri]$WebSocketUrl, $timeout.Token).GetAwaiter().GetResult()
        return $socket
    } catch {
        $socket.Dispose()
        throw [System.InvalidOperationException]::new("CDP_CONNECT_FAILED")
    } finally {
        $timeout.Dispose()
    }
}

function Invoke-Cdp([System.Net.WebSockets.ClientWebSocket]$Socket, [ref]$Counter, [string]$Method, [hashtable]$Parameters) {
    $Counter.Value++
    $requestId = [int]$Counter.Value
    $payload = [ordered]@{ id = $requestId; method = $Method; params = $Parameters } |
        ConvertTo-Json -Compress -Depth 20
    $bytes = [System.Text.Encoding]::UTF8.GetBytes($payload)
    $timeout = [System.Threading.CancellationTokenSource]::new([TimeSpan]::FromSeconds(30))
    try {
        [void]$Socket.SendAsync(
            [System.ArraySegment[byte]]::new($bytes),
            [System.Net.WebSockets.WebSocketMessageType]::Text,
            $true,
            $timeout.Token
        ).GetAwaiter().GetResult()
        do {
            $buffer = [byte[]]::new(65536)
            $stream = [IO.MemoryStream]::new()
            try {
                do {
                    $received = $Socket.ReceiveAsync(
                        [System.ArraySegment[byte]]::new($buffer), $timeout.Token
                    ).GetAwaiter().GetResult()
                    if ($received.MessageType -eq [System.Net.WebSockets.WebSocketMessageType]::Close) {
                        throw [System.InvalidOperationException]::new("CDP_SOCKET_CLOSED")
                    }
                    $stream.Write($buffer, 0, $received.Count)
                } while (-not $received.EndOfMessage)
                $response = [System.Text.Encoding]::UTF8.GetString($stream.ToArray()) | ConvertFrom-Json
            } finally {
                $stream.Dispose()
            }
        } while (-not $response.PSObject.Properties["id"] -or $response.id -ne $requestId)
        if ($response.PSObject.Properties["error"]) {
            throw [System.InvalidOperationException]::new("CDP_COMMAND_FAILED")
        }
        return $response
    } finally {
        $timeout.Dispose()
    }
}

function Invoke-CdpExpression([System.Net.WebSockets.ClientWebSocket]$Socket, [ref]$Counter, [string]$Expression) {
    $response = Invoke-Cdp $Socket $Counter "Runtime.evaluate" @{
        expression = $Expression
        awaitPromise = $true
        returnByValue = $true
    }
    if (-not $response.PSObject.Properties["result"] -or
        -not $response.result.PSObject.Properties["result"]) {
        throw [System.InvalidOperationException]::new("CDP_EXPRESSION_FAILED")
    }
    if ($response.result.PSObject.Properties["exceptionDetails"] -and
        $null -ne $response.result.exceptionDetails) {
        throw [System.InvalidOperationException]::new("CDP_EVALUATION_EXCEPTION")
    }
    $runtimeResult = $response.result.result
    if ($runtimeResult.type -eq "undefined" -or -not $runtimeResult.PSObject.Properties["value"]) {
        throw [System.InvalidOperationException]::new("CDP_EXPRESSION_UNDEFINED")
    }
    return $runtimeResult.value
}

function Invoke-InstalledWebView([System.Diagnostics.Process]$Desktop, [int]$Port, [string]$Expression) {
    $target = Get-CdpTarget $Desktop $Port
    $socket = Connect-Cdp $target.webSocketDebuggerUrl
    $counter = 0
    try {
        return Invoke-CdpExpression $socket ([ref]$counter) $Expression
    } finally {
        try {
            [void]$socket.CloseAsync(
                [System.Net.WebSockets.WebSocketCloseStatus]::NormalClosure,
                "N07 E2E complete",
                [System.Threading.CancellationToken]::None
            ).GetAwaiter().GetResult()
        } catch {
            # Closing a test-only debugger transport must not alter the app result.
        }
        $socket.Dispose()
    }
}

function Wait-ForInstalledRuntime(
    [System.Diagnostics.Process]$Desktop,
    [int]$Port,
    [string]$Expression
) {
    $deadline = [DateTime]::UtcNow.AddSeconds(45)
    $last = [ordered]@{ invokeAvailable = $false; backendStatus = "bridge-unavailable"; diagnostics = @("NO_CDP_RESULT") }
    do {
        try {
            $last = Invoke-InstalledWebView $Desktop $Port $Expression
            if ($null -ne $last -and (
                $last.PSObject.Properties["invokeAvailable"] -and $last.invokeAvailable -eq $true -and
                $last.PSObject.Properties["backendStatus"] -and $last.backendStatus -eq "ready"
            )) {
                return $last
            }
        } catch {
            # The installed WebView is still initializing; no error detail is persisted.
            $code = if ($_.Exception.Message -match "^(WEBVIEW2_CDP_TIMEOUT|CDP_CONNECT_FAILED|CDP_COMMAND_FAILED|CDP_EXPRESSION_FAILED|CDP_EVALUATION_EXCEPTION|CDP_EXPRESSION_UNDEFINED|CDP_SOCKET_CLOSED)$") {
                $_.Exception.Message
            } else {
                "CDP_BRIDGE_FAILED"
            }
            $last = [ordered]@{ invokeAvailable = $false; backendStatus = "bridge-unavailable"; diagnostics = @($code) }
        }
        Start-Sleep -Milliseconds 250
    } while ([DateTime]::UtcNow -lt $deadline)
    if ($null -eq $last) {
        return [ordered]@{ invokeAvailable = $false; backendStatus = "bridge-unavailable"; diagnostics = @("NO_CDP_RESULT") }
    }
    return $last
}

function Stop-InstalledDesktop([System.Diagnostics.Process]$Desktop, [int]$BackendPid) {
    $clean = $false
    if (-not $Desktop.HasExited) {
        [void]$Desktop.CloseMainWindow()
        $clean = $Desktop.WaitForExit(20000)
    } else {
        $clean = $true
    }
    if (-not $clean) {
        # The PID belongs to this test's just-launched app; force is cleanup only and makes Gate L fail.
        Stop-Process -Id $Desktop.Id -Force -ErrorAction SilentlyContinue
        throw [System.TimeoutException]::new("DESKTOP_GRACEFUL_SHUTDOWN_TIMEOUT")
    }
    Start-Sleep -Milliseconds 800
    if ($BackendPid -and (Get-Process -Id $BackendPid -ErrorAction SilentlyContinue)) {
        throw [System.InvalidOperationException]::new("BACKEND_SURVIVED_DESKTOP_SHUTDOWN")
    }
    Require (Test-PortReleased 8765) "BACKEND_PORT_NOT_RELEASED"
    return $true
}

function Remove-OwnedTree([string]$Path, [string]$ExpectedPath, [string]$Marker, [string]$ExpectedMarker) {
    if (-not (Test-Path -LiteralPath $Path)) {
        return $true
    }
    $resolved = [IO.Path]::GetFullPath($Path)
    $expected = [IO.Path]::GetFullPath($ExpectedPath)
    Require ($resolved.Equals($expected, [StringComparison]::OrdinalIgnoreCase)) "OWNED_CLEANUP_PATH_MISMATCH"
    Require (Test-PathInside $resolved $Marker) "OWNED_CLEANUP_MARKER_PATH_MISMATCH"
    $item = Get-Item -LiteralPath $resolved -Force -ErrorAction Stop
    Require ($item.PSIsContainer) "OWNED_CLEANUP_NOT_DIRECTORY"
    Require (-not [bool]($item.Attributes -band [IO.FileAttributes]::ReparsePoint)) "OWNED_CLEANUP_REPARSE_POINT"
    $markerItem = Get-Item -LiteralPath $Marker -Force -ErrorAction SilentlyContinue
    Require ($null -ne $markerItem -and -not $markerItem.PSIsContainer) "OWNED_CLEANUP_MARKER_MISSING"
    Require (-not [bool]($markerItem.Attributes -band [IO.FileAttributes]::ReparsePoint)) "OWNED_CLEANUP_MARKER_REPARSE_POINT"
    Require ([IO.File]::ReadAllText($Marker, [Text.Encoding]::UTF8) -eq $ExpectedMarker) "OWNED_CLEANUP_MARKER_MISMATCH"
    for ($attempt = 0; $attempt -lt 5; $attempt++) {
        try {
            [void](Assert-TreeHasNoReparsePoints $resolved "OWNED_CLEANUP_REPARSE_POINT")
            Remove-Item -LiteralPath $resolved -Recurse -Force
            if (-not (Test-Path -LiteralPath $resolved)) {
                return $true
            }
        } catch {
            if ($attempt -eq 4) {
                throw
            }
            Start-Sleep -Milliseconds 500
        }
        Start-Sleep -Milliseconds 500
    }
    return $false
}

function Remove-OwnedInstallation(
    [string]$UninstallKey,
    [string]$ProductName,
    [string]$ExpectedInstallRoot
) {
    if (-not (Test-Path -LiteralPath $UninstallKey)) {
        return [ordered]@{
            attempted = $false
            registrationRemoved = $true
            installRootRemoved = $true
        }
    }
    Require (-not [string]::IsNullOrWhiteSpace($ExpectedInstallRoot)) "OWNED_INSTALL_ROOT_UNKNOWN"
    $install = Get-ItemProperty -LiteralPath $UninstallKey -ErrorAction Stop
    $displayName = [string]$install.DisplayName
    $installRoot = [IO.Path]::GetFullPath($install.InstallLocation.Trim('"'))
    $expectedRoot = [IO.Path]::GetFullPath($ExpectedInstallRoot)
    Require ($displayName -eq $ProductName) "OWNED_INSTALL_DISPLAY_NAME_MISMATCH"
    Require ($installRoot.Equals($expectedRoot, [StringComparison]::OrdinalIgnoreCase)) "OWNED_INSTALL_ROOT_MISMATCH"
    $installItem = Get-Item -LiteralPath $installRoot -Force -ErrorAction Stop
    Require ($installItem.PSIsContainer) "OWNED_INSTALL_ROOT_NOT_DIRECTORY"
    Require (-not [bool]($installItem.Attributes -band [IO.FileAttributes]::ReparsePoint)) "OWNED_INSTALL_ROOT_REPARSE_POINT"
    $uninstaller = Join-Path $installRoot "uninstall.exe"
    $uninstallerItem = Get-Item -LiteralPath $uninstaller -Force -ErrorAction Stop
    Require (-not $uninstallerItem.PSIsContainer) "OWNED_UNINSTALLER_NOT_FILE"
    Require (-not [bool]($uninstallerItem.Attributes -band [IO.FileAttributes]::ReparsePoint)) "OWNED_UNINSTALLER_REPARSE_POINT"
    $process = Start-Process -FilePath $uninstallerItem.FullName -ArgumentList "/S" -PassThru -Wait -WindowStyle Hidden
    Require ($process.ExitCode -eq 0) "OWNED_INSTALL_UNINSTALL_FAILED"
    Require (-not (Test-Path -LiteralPath $UninstallKey)) "OWNED_INSTALL_REGISTRATION_REMAINS"
    return [ordered]@{
        attempted = $true
        registrationRemoved = $true
        installRootRemoved = -not (Test-Path -LiteralPath $installRoot)
    }
}

function Save-Artifact([hashtable]$Artifact) {
    $serialized = $Artifact | ConvertTo-Json -Depth 20
    $unsafePatterns = [ordered]@{
        bearer = '(?i)Bearer\s+[A-Za-z0-9._~-]{12,}'
        credential = '(?i)"(?:authorization|cookie|cookies|sessdata|bili_jct|access_?token|api_?key|password)"\s*:\s*"(?!\*\*\*)'
        qrPayload = '(?i)"(?:qr_?code(?:_?(?:key|payload|url))?|qrcode(?:_?(?:key|payload|url))?)"\s*:\s*"(?!\*\*\*)'
    }
    $matches = @($unsafePatterns.Keys | Where-Object { $serialized -match $unsafePatterns[$_] })
    $Artifact["evidenceSecretSafety"] = [ordered]@{
        passed = ($matches.Count -eq 0)
        categories = $matches
        tokenRecorded = $false
        profileMaterialInArtifact = $false
    }
    [IO.File]::WriteAllText($artifactPath, ($Artifact | ConvertTo-Json -Depth 20), [Text.UTF8Encoding]::new($false))
    return $matches.Count -eq 0
}

Require (Test-PathInside $artifactBase $artifactRoot) "ARTIFACT_PATH_OUTSIDE_ROOT"
if (Test-Path -LiteralPath $artifactRoot) {
    $existingArtifactRoot = Get-Item -LiteralPath $artifactRoot -Force -ErrorAction Stop
    Require ($existingArtifactRoot.PSIsContainer) "ARTIFACT_PATH_NOT_DIRECTORY"
    Require (-not [bool]($existingArtifactRoot.Attributes -band [IO.FileAttributes]::ReparsePoint)) "ARTIFACT_PATH_REPARSE_POINT"
}
New-Item -ItemType Directory -Path $artifactRoot -Force | Out-Null
$installerItem = Get-Item -LiteralPath $Installer -ErrorAction Stop
Require ($installerItem.Extension -eq ".exe") "INSTALLER_NOT_EXECUTABLE"

$artifact = [ordered]@{
    phase = "N07"
    gate = "L"
    artifactSchema = 3
    runId = $RunId
    startedAt = [DateTime]::UtcNow.ToString("O")
    commit = Get-GitValue @("rev-parse", "HEAD") "unknown"
    worktreeState = Get-WorktreeState
    installer = [ordered]@{
        fileName = $installerItem.Name
        bytes = $installerItem.Length
        sha256 = (Get-FileHash -LiteralPath $installerItem.FullName -Algorithm SHA256).Hash.ToLowerInvariant()
    }
    packageIdentity = [ordered]@{
        productName = $ProductName
        identifier = $AppIdentifier
    }
    testIdentity = [ordered]@{
        source = $IdentitySource
        productName = $ProductName
        identifier = $AppIdentifier
        runId = $RunId
        generatedConfigOverlay = ($IdentitySource -eq "generated-config-overlay")
        configOverlay = $null
    }
    runtimePathClass = "installed-app"
    engineRootClass = "app-local-data"
    cdpBridge = "test-only WebView2 loopback bridge; no session token recorded"
    freshProductData = $false
    target = "bili:BV13x41117TL"
    checks = [ordered]@{}
    cleanShutdown = $false
    automatedPass = $false
}

$desktop = $null
$backendPid = 0
$environmentBefore = @{}
$webViewProfile = Join-Path ([IO.Path]::GetTempPath()) "mediacrawler-n07-webview-$runId"
$webViewMarker = Join-Path $webViewProfile $ownerMarkerName
$cdpPort = Get-FreePort
$dataCleanup = $false
$profileCleanup = $false
$installationCleanup = [ordered]@{
    attempted = $false
    registrationRemoved = $false
    installRootRemoved = $false
}
$cleanupFailureCodes = @{}
$installRoot = $null
$clearedPythonInheritedVariables = @()
$returnCode = 1

$initialExpression = @'
(async () => {
  const invoke = window.__TAURI_INTERNALS__?.invoke;
  if (typeof invoke !== "function") return { ok: false, stage: "tauri-invoke" };
  const snapshot = await invoke("backend_status");
  if (snapshot?.status !== "ready" || typeof snapshot.token !== "string") return { ok: false, stage: "backend-ready" };
  const request = async (method, path, body, authenticated = true) => {
    const headers = body === undefined ? {} : { "Content-Type": "application/json" };
    if (authenticated) headers.Authorization = `Bearer ${snapshot.token}`;
    const response = await fetch(`${snapshot.baseUrl}${path}`, {
      method, headers, body: body === undefined ? undefined : JSON.stringify(body),
    });
    let value = null;
    try { value = await response.json(); } catch { /* status-only evidence */ }
    return { status: response.status, value };
  };
  const unauthenticated = await request("GET", "/api/engines", undefined, false);
  const initial = await request("GET", "/api/engines");
  const initialYtDlp = initial.value?.find((item) => item.engineId === "yt-dlp");
  const core = initial.value?.find((item) => item.engineId === "mediacrawler");
  if (unauthenticated.status !== 401 || initial.status !== 200 ||
      initialYtDlp?.installationStatus !== "not_installed" || initialYtDlp?.enabled ||
      core?.installationStatus !== "installed") {
    return { ok: false, stage: "initial-state", unauthenticatedStatus: unauthenticated.status, initialStatus: initial.status };
  }
  const installed = await request("POST", "/api/engines/yt-dlp/install", {});
  if (installed.status !== 200 || installed.value?.installationStatus !== "installed" ||
      installed.value?.health !== "healthy" || installed.value?.enabled) {
    return { ok: false, stage: "install", status: installed.status };
  }
  const enabled = await request("POST", "/api/engines/yt-dlp/enable", {});
  if (enabled.status !== 200 || !enabled.value?.enabled || enabled.value?.health !== "healthy") {
    return { ok: false, stage: "enable", status: enabled.status };
  }
  const taskInput = {
    platform: "bili", crawlerType: "detail", input: "https://www.bilibili.com/video/BV13x41117TL",
    loginType: "qrcode", maxItems: 1, comments: false, subComments: false, saveOption: "jsonl",
    headless: true, browserMode: "managed", proxyMode: "none", proxyUrl: "", cookies: "",
    allowedEngineIds: ["yt-dlp"],
  };
  const created = await request("POST", "/api/tasks", taskInput);
  if (created.status !== 200 || created.value?.engineId !== "yt-dlp") {
    return { ok: false, stage: "task-create", status: created.status };
  }
  const started = await request("POST", `/api/tasks/${encodeURIComponent(created.value.id)}/start`);
  if (started.status !== 200) return { ok: false, stage: "task-start", status: started.status };
  let task = null;
  const deadline = Date.now() + 150000;
  while (Date.now() < deadline) {
    const observed = await request("GET", `/api/tasks/${encodeURIComponent(created.value.id)}`);
    if (observed.status !== 200) return { ok: false, stage: "task-poll", status: observed.status };
    task = observed.value;
    if (["completed", "failed", "cancelled"].includes(task.status)) break;
    await new Promise((resolve) => setTimeout(resolve, 500));
  }
  if (!task || task.status !== "completed" || task.engineId !== "yt-dlp") {
    return { ok: false, stage: "task-terminal", taskStatus: task?.status || "timeout" };
  }
  const result = await request("GET", `/api/tasks/${encodeURIComponent(created.value.id)}/results`);
  if (result.status !== 200 || result.value?.status !== "available" || result.value?.recordCount < 1) {
    return { ok: false, stage: "task-result", status: result.status };
  }
  return {
    ok: true,
    unauthenticatedStatus: unauthenticated.status,
    initial: { coreStatus: core.installationStatus, ytDlpStatus: initialYtDlp.installationStatus },
    installed: { engineId: enabled.value.engineId, engineVersion: enabled.value.installedVersion, health: enabled.value.health },
    task: { id: task.id, status: task.status, engineId: task.engineId, engineVersion: task.engineVersion },
    result: { status: result.value.status, recordCount: result.value.recordCount },
  };
})()
'@

$bridgeProbeExpression = @'
(() => ({
  documentReady: document.readyState,
  originClass: location.protocol === "http:" && location.hostname === "tauri.localhost" ? "tauri-localhost" : "other",
  invokeType: typeof (window.__TAURI_INTERNALS__ && window.__TAURI_INTERNALS__.invoke),
}))()
'@

$startupExpression = @'
(async () => {
  try {
    const bridge = window.__TAURI_INTERNALS__;
    if (!bridge || typeof bridge.invoke !== "function") {
      return { invokeAvailable: false, backendStatus: "unavailable", diagnostics: [] };
    }
    const snapshot = await bridge.invoke("backend_status");
    return {
      invokeAvailable: true,
      backendStatus: snapshot && snapshot.status ? String(snapshot.status) : "unavailable",
      diagnostics: [],
    };
  } catch {
    return { invokeAvailable: true, backendStatus: "invoke-failed", diagnostics: ["TAURI_INVOKE_REJECTED"] };
  }
})()
'@

try {
    Require ($ProductName -eq "MediaCrawler Desktop N07 $RunId") "TEST_PRODUCT_IDENTITY_UNEXPECTED"
    Require ($AppIdentifier -eq "com.mediacrawler.desktop.n07.$RunId") "TEST_APP_IDENTIFIER_UNEXPECTED"
    Require (-not $env:LOCALAPPDATA.StartsWith("D:\\WpSystem\\", [StringComparison]::OrdinalIgnoreCase)) "N07_APP_CONTAINER_CONTEXT"
    Set-ProcessEnvironment @{ CODEX_WINDOWS_SANDBOX_PACKAGE_FAMILY = $null } $environmentBefore
    $artifact.launchContext = [ordered]@{
        localAppDataClass = "ordinary-user-profile"
        codexSandboxPackageFamilyRemoved = $true
    }
    if ($IdentitySource -eq "generated-config-overlay") {
        Require (-not [string]::IsNullOrWhiteSpace($ConfigOverlayPath)) "CONFIG_OVERLAY_MISSING"
        $overlayItem = Get-Item -LiteralPath $ConfigOverlayPath -Force -ErrorAction Stop
        Require (-not $overlayItem.PSIsContainer) "CONFIG_OVERLAY_NOT_FILE"
        Require (-not [bool]($overlayItem.Attributes -band [IO.FileAttributes]::ReparsePoint)) "CONFIG_OVERLAY_REPARSE_POINT"
        try {
            $overlay = Get-Content -LiteralPath $overlayItem.FullName -Raw | ConvertFrom-Json
        } catch {
            throw [System.InvalidOperationException]::new("CONFIG_OVERLAY_INVALID")
        }
        Require-ExactProperties $overlay @("productName", "identifier") "CONFIG_OVERLAY_SHAPE_UNEXPECTED"
        Require ([string](Get-ManifestProperty $overlay "productName" "CONFIG_OVERLAY_INVALID") -eq $ProductName) "CONFIG_OVERLAY_PRODUCT_NAME_MISMATCH"
        Require ([string](Get-ManifestProperty $overlay "identifier" "CONFIG_OVERLAY_INVALID") -eq $AppIdentifier) "CONFIG_OVERLAY_APP_IDENTIFIER_MISMATCH"
        $artifact.testIdentity.configOverlay = [ordered]@{
            fileName = $overlayItem.Name
            bytes = $overlayItem.Length
            sha256 = (Get-FileHash -LiteralPath $overlayItem.FullName -Algorithm SHA256).Hash.ToLowerInvariant()
        }
    } else {
        Require ([string]::IsNullOrWhiteSpace($ConfigOverlayPath)) "PREBUILT_INSTALLER_CONFIG_OVERLAY_UNEXPECTED"
        $artifact.testIdentity.configOverlay = [ordered]@{
            verified = $false
            reason = "prebuilt installer metadata supplied by caller"
        }
    }
    Require ($installerItem.Name -like ($ProductName + "_*-setup.exe")) "INSTALLER_IDENTITY_FILE_NAME_UNEXPECTED"
    Require (Test-PortReleased 8765) "PORT_8765_ALREADY_IN_USE"
    Require (-not (Test-Path -LiteralPath $uninstallKey)) "EXISTING_DESKTOP_INSTALLATION"
    Require (-not (Test-Path -LiteralPath $appDataBase)) "EXISTING_PRODUCT_DATA"
    New-Item -ItemType Directory -Path $appDataBase -Force | Out-Null
    [IO.File]::WriteAllText($ownerMarker, $runId, [Text.UTF8Encoding]::new($false))
    New-Item -ItemType Directory -Path $webViewProfile -Force | Out-Null
    [IO.File]::WriteAllText($webViewMarker, $runId, [Text.UTF8Encoding]::new($false))
    $artifact.freshProductData = $true
    $artifact.testIdentity.freshPreflight = $true

    $installerProcess = Start-Process -FilePath $installerItem.FullName -ArgumentList "/S" -PassThru -Wait
    Require ($installerProcess.ExitCode -eq 0) "INSTALLER_FAILED"
    $install = Get-ItemProperty -LiteralPath $uninstallKey -ErrorAction Stop
    Require ([string]$install.DisplayName -eq $ProductName) "INSTALLED_PRODUCT_IDENTITY_UNEXPECTED"
    Require (Test-NonEmptyString $install.InstallLocation) "INSTALLED_LOCATION_MISSING"
    $installRoot = [IO.Path]::GetFullPath($install.InstallLocation.Trim('"'))
    $installRootItem = Get-Item -LiteralPath $installRoot -Force -ErrorAction Stop
    Require ($installRootItem.PSIsContainer) "INSTALLED_LOCATION_NOT_DIRECTORY"
    Require (-not [bool]($installRootItem.Attributes -band [IO.FileAttributes]::ReparsePoint)) "INSTALLED_LOCATION_REPARSE_POINT"
    $appPath = Join-Path $installRoot "mediacrawler-desktop.exe"
    Require (Test-Path -LiteralPath $appPath -PathType Leaf) "INSTALLED_DESKTOP_MISSING"
    $appItem = Get-Item -LiteralPath $appPath -Force -ErrorAction Stop
    Require (-not [bool]($appItem.Attributes -band [IO.FileAttributes]::ReparsePoint)) "INSTALLED_DESKTOP_REPARSE_POINT"

    $clearedPythonInheritedVariables = @(Clear-PythonInheritedEnvironment $environmentBefore)
    $environment = @{
        PATH = "$env:SystemRoot\System32;$env:SystemRoot"
        WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS = "--remote-debugging-port=$cdpPort --remote-allow-origins=http://localhost"
        WEBVIEW2_USER_DATA_FOLDER = $webViewProfile
        MEDIACRAWLER_DEV_ROOT = $null
        MEDIACRAWLER_DATA_ROOT = $null
        MEDIACRAWLER_RESULTS_ROOT = $null
        MEDIACRAWLER_CRAWLER_WORK_ROOT = $null
        MEDIACRAWLER_ENGINE_ROOT = $null
        MEDIACRAWLER_CRAWLER_EXECUTABLE = $null
        MEDIACRAWLER_RUNTIME_MODE = $null
        MEDIACRAWLER_API_TOKEN = $null
        MEDIACRAWLER_READY_TOKEN = $null
        VITE_API_MODE = $null
        CODEX_WINDOWS_SANDBOX_PACKAGE_FAMILY = $null
    }
    Set-ProcessEnvironment $environment $environmentBefore
    $artifact.checks.launchEnvironment = [ordered]@{
        inheritedPythonEnvironmentSanitized = $true
        clearedVariableCount = $clearedPythonInheritedVariables.Count
        pathClass = "system-only"
        codexSandboxPackageFamilyRemoved = $true
    }

    $desktop = Start-Process -FilePath $appPath -WorkingDirectory $installRoot -PassThru -WindowStyle Hidden
    $firstBackend = @(Get-OwnedBackend $desktop.Id $installRoot)
    $maxOwnedBackendCount = $firstBackend.Count
    $deadline = [DateTime]::UtcNow.AddSeconds(60)
    while ($firstBackend.Count -ne 1 -and [DateTime]::UtcNow -lt $deadline) {
        Start-Sleep -Milliseconds 150
        $firstBackend = @(Get-OwnedBackend $desktop.Id $installRoot)
        $maxOwnedBackendCount = [Math]::Max($maxOwnedBackendCount, $firstBackend.Count)
    }
    $installedBackends = @(Get-InstalledBackendCandidates $installRoot)
    $directInstalledBackends = @($installedBackends | Where-Object { $_.ParentProcessId -eq $desktop.Id })
    $bridgeProbe = Invoke-InstalledWebView $desktop $cdpPort $bridgeProbeExpression
    $artifact.checks.cdpTarget = $bridgeProbe
    $startupSnapshot = Wait-ForInstalledRuntime $desktop $cdpPort $startupExpression
    $webViewDebugProcessCount = @(
        Get-CimInstance Win32_Process -Filter "Name='msedgewebview2.exe'" | Where-Object {
            $_.CommandLine -and $_.CommandLine -like "*--remote-debugging-port=$cdpPort*"
        }
    ).Count
    $artifact.checks.startupOwnership = [ordered]@{
        desktopStarted = $true
        desktopPid = $desktop.Id
        directInstalledChildCount = $directInstalledBackends.Count
        ownedInstalledBackendCount = $firstBackend.Count
        maxOwnedInstalledBackendCount = $maxOwnedBackendCount
        installedBackendCount = $installedBackends.Count
        webViewDebugProcessCount = $webViewDebugProcessCount
        backendSnapshot = $startupSnapshot
    }
    Require ($firstBackend.Count -eq 1) "INSTALLED_BACKEND_NOT_OWNED"
    Require ($installedBackends.Count -eq 1) "INSTALLED_BACKEND_COUNT_UNEXPECTED"
    $backendPid = [int]$firstBackend[0].ProcessId
    Require ($startupSnapshot.invokeAvailable -eq $true -and $startupSnapshot.backendStatus -eq "ready") "INSTALLED_RUNTIME_NOT_READY"

    $first = Invoke-InstalledWebView $desktop $cdpPort $initialExpression
    $artifact.checks.firstLaunchApi = $first
    Require ($first.ok -eq $true) "INSTALLED_PRODUCT_LIFECYCLE_FAILED"
    $installedVersion = [string]$first.installed.engineVersion
    Require ($first.installed.engineId -eq "yt-dlp" -and $installedVersion -match "^[0-9]+(?:\.[0-9]+){2}$") "INSTALLED_ENGINE_VERSION_UNEXPECTED"
    Require ($first.task.engineId -eq "yt-dlp" -and [string]$first.task.engineVersion -eq $installedVersion) "INSTALLED_TASK_PROVENANCE_UNEXPECTED"
    $wheelVersion = ConvertTo-CanonicalDottedVersion $installedVersion "INSTALLED_ENGINE_VERSION_UNEXPECTED"

    $engineVersionRoot = Join-Path (Join-Path $dataRoot "engines\yt-dlp") $installedVersion
    $manifestPath = Join-Path $engineVersionRoot "engine-manifest.json"
    Require (Test-Path -LiteralPath $manifestPath -PathType Leaf) "INSTALLED_ENGINE_MANIFEST_MISSING"
    [void](Assert-TreeHasNoReparsePoints $engineVersionRoot "INSTALLED_ENGINE_REPARSE_POINT")
    $manifest = Get-Content -LiteralPath $manifestPath -Raw | ConvertFrom-Json
    Require-ExactProperties $manifest @("schema", "engineId", "version", "runtime", "wheel", "files") "INSTALLED_ENGINE_MANIFEST_SHAPE_UNEXPECTED"
    Require ([string](Get-ManifestProperty $manifest "engineId" "INSTALLED_ENGINE_MANIFEST_INVALID") -eq "yt-dlp") "INSTALLED_ENGINE_MANIFEST_INVALID"
    Require ([string](Get-ManifestProperty $manifest "version" "INSTALLED_ENGINE_MANIFEST_INVALID") -eq $installedVersion) "INSTALLED_ENGINE_MANIFEST_INVALID"
    Require ([string](Get-ManifestProperty $manifest "schema" "INSTALLED_ENGINE_MANIFEST_INVALID") -eq "yt-dlp-isolated-python-wheel-v1") "INSTALLED_ENGINE_MANIFEST_SCHEMA_UNEXPECTED"
    $runtimeManifest = Get-ManifestProperty $manifest "runtime" "INSTALLED_RUNTIME_MANIFEST_MISSING"
    $wheelManifest = Get-ManifestProperty $manifest "wheel" "INSTALLED_WHEEL_MANIFEST_MISSING"
    $filesManifest = Get-ManifestProperty $manifest "files" "INSTALLED_FILES_MANIFEST_MISSING"
    Require-ExactProperties $runtimeManifest @("version", "architecture", "archive", "interpreter", "pth", "license") "INSTALLED_RUNTIME_MANIFEST_SHAPE_UNEXPECTED"
    Require-ExactProperties $wheelManifest @("path", "sha256", "bytes", "licenseSpdx", "license") "INSTALLED_WHEEL_MANIFEST_SHAPE_UNEXPECTED"
    $runtimeVersion = [string](Get-ManifestProperty $runtimeManifest "version" "INSTALLED_RUNTIME_VERSION_MISSING")
    Require ($runtimeVersion -match "^[0-9]+(?:\.[0-9]+){2}$") "INSTALLED_RUNTIME_VERSION_UNEXPECTED"
    $runtimeParts = $runtimeVersion.Split(".")
    $runtimeArchitecture = [string](Get-ManifestProperty $runtimeManifest "architecture" "INSTALLED_RUNTIME_ARCHITECTURE_MISSING")
    Require ($runtimeArchitecture -eq "x86_64") "INSTALLED_RUNTIME_ARCHITECTURE_UNEXPECTED"
    $runtimeArchive = Get-ManifestProperty $runtimeManifest "archive" "INSTALLED_RUNTIME_ARCHIVE_MISSING"
    $runtimeInterpreter = Get-ManifestProperty $runtimeManifest "interpreter" "INSTALLED_RUNTIME_INTERPRETER_MISSING"
    $runtimePth = Get-ManifestProperty $runtimeManifest "pth" "INSTALLED_RUNTIME_PTH_MISSING"
    $runtimeLicense = Get-ManifestProperty $runtimeManifest "license" "INSTALLED_RUNTIME_LICENSE_MISSING"
    $wheelLicense = Get-ManifestProperty $wheelManifest "license" "INSTALLED_WHEEL_LICENSE_MISSING"
    Require-ExactProperties $runtimeArchive @("asset", "sha256", "bytes", "licenseSpdx") "INSTALLED_RUNTIME_ARCHIVE_SHAPE_UNEXPECTED"
    Require-ExactProperties $runtimeInterpreter @("path") "INSTALLED_RUNTIME_INTERPRETER_SHAPE_UNEXPECTED"
    Require-ExactProperties $runtimePth @("path") "INSTALLED_RUNTIME_PTH_SHAPE_UNEXPECTED"
    Require-ExactProperties $runtimeLicense @("path", "sha256") "INSTALLED_RUNTIME_LICENSE_SHAPE_UNEXPECTED"
    Require-ExactProperties $wheelLicense @("path", "wheelPath", "sha256") "INSTALLED_WHEEL_LICENSE_SHAPE_UNEXPECTED"
    $runtimeArchiveAsset = [string](Get-ManifestProperty $runtimeArchive "asset" "INSTALLED_RUNTIME_ARCHIVE_INVALID")
    $runtimeArchiveHash = [string](Get-ManifestProperty $runtimeArchive "sha256" "INSTALLED_RUNTIME_ARCHIVE_INVALID")
    $runtimeArchiveBytes = Get-ManifestProperty $runtimeArchive "bytes" "INSTALLED_RUNTIME_ARCHIVE_INVALID"
    $runtimeArchiveLicense = Get-ManifestProperty $runtimeArchive "licenseSpdx" "INSTALLED_RUNTIME_ARCHIVE_INVALID"
    Require ($runtimeArchiveAsset -eq ("python-" + $runtimeVersion + "-embed-amd64.zip")) "INSTALLED_RUNTIME_ARCHIVE_UNEXPECTED"
    Require (Test-Sha256 $runtimeArchiveHash) "INSTALLED_RUNTIME_ARCHIVE_HASH_UNEXPECTED"
    Require (Test-PositiveInteger $runtimeArchiveBytes) "INSTALLED_RUNTIME_ARCHIVE_BYTES_UNEXPECTED"
    Require (Test-NonEmptyString $runtimeArchiveLicense) "INSTALLED_RUNTIME_ARCHIVE_LICENSE_UNEXPECTED"
    $interpreterRelative = [string](Get-ManifestProperty $runtimeInterpreter "path" "INSTALLED_RUNTIME_INTERPRETER_INVALID")
    $pthRelative = [string](Get-ManifestProperty $runtimePth "path" "INSTALLED_RUNTIME_PTH_INVALID")
    $runtimeLicenseRelative = [string](Get-ManifestProperty $runtimeLicense "path" "INSTALLED_RUNTIME_LICENSE_INVALID")
    $runtimeLicenseHash = [string](Get-ManifestProperty $runtimeLicense "sha256" "INSTALLED_RUNTIME_LICENSE_INVALID")
    $wheelRelative = [string](Get-ManifestProperty $wheelManifest "path" "INSTALLED_WHEEL_MANIFEST_INVALID")
    $wheelHash = [string](Get-ManifestProperty $wheelManifest "sha256" "INSTALLED_WHEEL_MANIFEST_INVALID")
    $wheelBytes = Get-ManifestProperty $wheelManifest "bytes" "INSTALLED_WHEEL_MANIFEST_INVALID"
    $wheelLicenseSpdx = Get-ManifestProperty $wheelManifest "licenseSpdx" "INSTALLED_WHEEL_MANIFEST_INVALID"
    $wheelLicenseRelative = [string](Get-ManifestProperty $wheelLicense "path" "INSTALLED_WHEEL_LICENSE_INVALID")
    $wheelLicenseWheelPath = [string](Get-ManifestProperty $wheelLicense "wheelPath" "INSTALLED_WHEEL_LICENSE_INVALID")
    $wheelLicenseHash = [string](Get-ManifestProperty $wheelLicense "sha256" "INSTALLED_WHEEL_LICENSE_INVALID")
    Require ($interpreterRelative -eq "runtime/python.exe") "INSTALLED_PYTHON_LAUNCHER_PATH_UNEXPECTED"
    Require ($pthRelative -eq ("runtime/python" + $runtimeParts[0] + $runtimeParts[1] + "._pth")) "INSTALLED_PTH_PATH_UNEXPECTED"
    Require ($runtimeLicenseRelative -eq "runtime/LICENSE.txt") "INSTALLED_PYTHON_LICENSE_PATH_UNEXPECTED"
    Require ($wheelRelative -eq ("runtime/yt_dlp-" + $wheelVersion + "-py3-none-any.whl")) "INSTALLED_WHEEL_PATH_UNEXPECTED"
    Require ($wheelLicenseRelative -eq "runtime/yt-dlp-LICENSE.txt") "INSTALLED_WHEEL_LICENSE_PATH_UNEXPECTED"
    Require ($wheelLicenseWheelPath -eq ("yt_dlp-" + $wheelVersion + ".dist-info/licenses/LICENSE")) "INSTALLED_WHEEL_LICENSE_ORIGIN_UNEXPECTED"
    Require (Test-Sha256 $runtimeLicenseHash) "INSTALLED_PYTHON_LICENSE_HASH_UNEXPECTED"
    Require (Test-Sha256 $wheelHash) "INSTALLED_WHEEL_HASH_UNEXPECTED"
    Require (Test-PositiveInteger $wheelBytes) "INSTALLED_WHEEL_BYTES_UNEXPECTED"
    Require (Test-NonEmptyString $wheelLicenseSpdx) "INSTALLED_WHEEL_LICENSE_SPDX_UNEXPECTED"
    Require (Test-Sha256 $wheelLicenseHash) "INSTALLED_WHEEL_LICENSE_HASH_UNEXPECTED"
    $runtimeRoot = Join-Path $engineVersionRoot "runtime"
    $pythonExecutable = Resolve-ManifestFile $engineVersionRoot $interpreterRelative "INSTALLED_PYTHON_LAUNCHER_PATH_UNEXPECTED"
    $pthPath = Resolve-ManifestFile $engineVersionRoot $pthRelative "INSTALLED_PTH_PATH_UNEXPECTED"
    $wheelPath = Resolve-ManifestFile $engineVersionRoot $wheelRelative "INSTALLED_WHEEL_PATH_UNEXPECTED"
    $wheelLicensePath = Resolve-ManifestFile $engineVersionRoot $wheelLicenseRelative "INSTALLED_WHEEL_LICENSE_PATH_UNEXPECTED"
    $pythonLicensePath = Resolve-ManifestFile $engineVersionRoot $runtimeLicenseRelative "INSTALLED_PYTHON_LICENSE_PATH_UNEXPECTED"
    Require (Test-Path -LiteralPath $pythonExecutable -PathType Leaf) "INSTALLED_PYTHON_LAUNCHER_MISSING"
    Require (Test-Path -LiteralPath $pthPath -PathType Leaf) "INSTALLED_PTH_MISSING"
    $manifestHashes = @{}
    foreach ($property in @($filesManifest.PSObject.Properties)) {
        $relative = [string]$property.Name
        $digest = [string]$property.Value
        Require (Test-ManifestRelativePath $relative) "INSTALLED_FILES_MANIFEST_PATH_UNEXPECTED"
        Require ($relative -like "runtime/*") "INSTALLED_FILES_MANIFEST_LAYOUT_UNEXPECTED"
        Require (Test-Sha256 $digest) "INSTALLED_FILES_MANIFEST_HASH_UNEXPECTED"
        Require (-not $manifestHashes.ContainsKey($relative)) "INSTALLED_FILES_MANIFEST_DUPLICATE_PATH"
        [void](Resolve-ManifestFile $engineVersionRoot $relative "INSTALLED_FILES_MANIFEST_PATH_UNEXPECTED")
        $manifestHashes[$relative] = $digest
    }
    foreach ($requiredRelative in @($interpreterRelative, $pthRelative, $wheelRelative, $wheelLicenseRelative, $runtimeLicenseRelative)) {
        Require ($manifestHashes.ContainsKey($requiredRelative)) "INSTALLED_REQUIRED_RUNTIME_FILE_UNMANIFESTED"
    }
    $actualHashes = Get-OwnedTreeFileHashes $engineVersionRoot "INSTALLED_ENGINE_REPARSE_POINT"
    Require ($actualHashes.Contains("engine-manifest.json")) "INSTALLED_ENGINE_MANIFEST_MISSING"
    [void]$actualHashes.Remove("engine-manifest.json")
    Require ($actualHashes.Count -eq $manifestHashes.Count) "INSTALLED_ENGINE_FILES_COUNT_UNEXPECTED"
    foreach ($relative in $manifestHashes.Keys) {
        Require ($actualHashes.Contains($relative)) "INSTALLED_ENGINE_FILE_MISSING"
        Require ($actualHashes[$relative] -eq $manifestHashes[$relative]) "INSTALLED_ENGINE_FILE_HASH_MISMATCH"
    }
    Require ($actualHashes[$wheelRelative] -eq $wheelHash) "INSTALLED_WHEEL_HASH_MISMATCH"
    Require ($actualHashes[$wheelLicenseRelative] -eq $wheelLicenseHash) "INSTALLED_WHEEL_LICENSE_HASH_MISMATCH"
    Require ($actualHashes[$runtimeLicenseRelative] -eq $runtimeLicenseHash) "INSTALLED_PYTHON_LICENSE_HASH_MISMATCH"
    $pthContent = [IO.File]::ReadAllText($pthPath, [Text.Encoding]::UTF8)
    $expectedPth = "python$($runtimeParts[0])$($runtimeParts[1]).zip`n.`n$($wheelRelative.Split('/')[-1])`n"
    Require ($pthContent -eq $expectedPth) "INSTALLED_PTH_CONTENT_UNEXPECTED"
    Require (-not $pthContent.Contains($repoRoot)) "INSTALLED_PTH_REFERENCES_WORKSPACE"
    $launcherOutput = @()
    $launcherExitCode = -1
    Push-Location $runtimeRoot
    try {
        $launcherOutput = @(& $pythonExecutable -I -s -E -B -m yt_dlp --version 2>&1)
        $launcherExitCode = $LASTEXITCODE
    } finally {
        Pop-Location
    }
    $launcherVersion = (@($launcherOutput | ForEach-Object { $_.ToString().Trim() } | Where-Object { $_ }) -join "`n").Trim()
    $launcherCanonicalVersion = ConvertTo-CanonicalDottedVersion $launcherVersion "INSTALLED_PYTHON_LAUNCHER_INVOCATION_UNEXPECTED"
    $artifact.checks.launcherInvocation = [ordered]@{
        ownedRuntimeLauncher = $true
        isolatedInterpreterFlagsApplied = $true
        module = "yt_dlp"
        workingDirectoryClass = "runtime"
        exitCode = $launcherExitCode
        reportedVersion = $launcherVersion
        canonicalVersion = $launcherCanonicalVersion
    }
    Require ($launcherExitCode -eq 0 -and $launcherCanonicalVersion -eq $wheelVersion) "INSTALLED_PYTHON_LAUNCHER_INVOCATION_UNEXPECTED"
    $artifact.checks.firstLaunch = [ordered]@{
        unauthenticatedEnginesStatus = [int]$first.unauthenticatedStatus
        backendOwnedByInstalledApp = $true
        engine = $first.installed
        task = $first.task
        result = $first.result
        runtime = [ordered]@{
            pythonVersion = $runtimeVersion
            architecture = $runtimeArchitecture
            archiveAsset = $runtimeArchiveAsset
            archiveSha256 = $runtimeArchiveHash
            launcher = $interpreterRelative
            pth = $pthRelative
            pythonLicenseSha256 = $runtimeLicenseHash
        }
        wheel = [ordered]@{
            asset = $wheelRelative
            sha256 = $wheelHash
            licenseSha256 = $wheelLicenseHash
        }
        manifestFilesCount = $manifestHashes.Count
        allPayloadFilesUnderRuntime = $true
    }
    [void](Stop-InstalledDesktop $desktop $backendPid)
    $desktop = $null
    $backendPid = 0

    $desktop = Start-Process -FilePath $appPath -WorkingDirectory $installRoot -PassThru -WindowStyle Hidden
    $secondBackend = @(Get-OwnedBackend $desktop.Id $installRoot)
    $deadline = [DateTime]::UtcNow.AddSeconds(60)
    while ($secondBackend.Count -ne 1 -and [DateTime]::UtcNow -lt $deadline) {
        Start-Sleep -Milliseconds 150
        $secondBackend = @(Get-OwnedBackend $desktop.Id $installRoot)
    }
    Require ($secondBackend.Count -eq 1) "RESTARTED_BACKEND_NOT_OWNED"
    $backendPid = [int]$secondBackend[0].ProcessId
    $restartStartup = Wait-ForInstalledRuntime $desktop $cdpPort $startupExpression
    $artifact.checks.restartStartup = $restartStartup
    Require ($restartStartup.invokeAvailable -eq $true -and $restartStartup.backendStatus -eq "ready") "RESTARTED_RUNTIME_NOT_READY"
    $taskIdJson = $first.task.id | ConvertTo-Json -Compress
    $restartExpression = @"
(async () => {
  const invoke = window.__TAURI_INTERNALS__?.invoke;
  if (typeof invoke !== "function") return { ok: false, stage: "tauri-invoke" };
  const snapshot = await invoke("backend_status");
  if (snapshot?.status !== "ready" || typeof snapshot.token !== "string") return { ok: false, stage: "backend-ready" };
  const request = async (method, path, body) => {
    const headers = body === undefined ? { Authorization: "Bearer " + snapshot.token } : {
      Authorization: "Bearer " + snapshot.token, "Content-Type": "application/json"
    };
    const response = await fetch(snapshot.baseUrl + path, {
      method, headers, body: body === undefined ? undefined : JSON.stringify(body),
    });
    let value = null;
    try { value = await response.json(); } catch { /* status-only evidence */ }
    return { status: response.status, value };
  };
  const taskId = $taskIdJson;
  const engines = await request("GET", "/api/engines");
  const ytDlp = engines.value?.find((item) => item.engineId === "yt-dlp");
  const task = await request("GET", "/api/tasks/" + encodeURIComponent(taskId));
  const result = await request("GET", "/api/tasks/" + encodeURIComponent(taskId) + "/results");
  if (engines.status !== 200 || ytDlp?.installationStatus !== "installed" || ytDlp?.health !== "healthy" ||
      !ytDlp?.enabled || task.status !== 200 || task.value?.status !== "completed" ||
      task.value?.engineId !== "yt-dlp" || result.status !== 200 || result.value?.status !== "available") {
    return { ok: false, stage: "restart-persistence" };
  }
  const removed = await request("POST", "/api/engines/yt-dlp/uninstall", {});
  const afterRemoval = await request("GET", "/api/engines");
  const removedYtDlp = afterRemoval.value?.find((item) => item.engineId === "yt-dlp");
  const retainedResult = await request("GET", "/api/tasks/" + encodeURIComponent(taskId) + "/results");
  if (removed.status !== 200 || removedYtDlp?.installationStatus !== "not_installed" ||
      retainedResult.status !== 200 || retainedResult.value?.status !== "available") {
    return { ok: false, stage: "uninstall" };
  }
  const coreInput = {
    platform: "bili", crawlerType: "detail", input: "https://www.bilibili.com/video/BV13x41117TL",
    loginType: "qrcode", maxItems: 1, comments: false, subComments: false, saveOption: "jsonl",
    headless: true, browserMode: "managed", proxyMode: "none", proxyUrl: "", cookies: "",
    allowedEngineIds: ["mediacrawler"],
  };
  const coreCreated = await request("POST", "/api/tasks", coreInput);
  if (coreCreated.status !== 200 || coreCreated.value?.engineId !== "mediacrawler") {
    return { ok: false, stage: "core-create", status: coreCreated.status };
  }
  const coreStarted = await request("POST", "/api/tasks/" + encodeURIComponent(coreCreated.value.id) + "/start");
  if (coreStarted.status !== 200) return { ok: false, stage: "core-start", status: coreStarted.status };
  let coreTask = null;
  const coreDeadline = Date.now() + 45000;
  while (Date.now() < coreDeadline) {
    const observed = await request("GET", "/api/tasks/" + encodeURIComponent(coreCreated.value.id));
    if (observed.status !== 200) return { ok: false, stage: "core-poll", status: observed.status };
    coreTask = observed.value;
    if (["starting", "waiting_login", "running"].includes(coreTask.status)) break;
    if (["completed", "failed", "cancelled"].includes(coreTask.status)) break;
    await new Promise((resolve) => setTimeout(resolve, 400));
  }
  if (!coreTask || coreTask.status === "failed") return { ok: false, stage: "core-runtime", coreStatus: coreTask?.status || "timeout" };
  if (!["completed", "cancelled"].includes(coreTask.status)) {
    const stopped = await request("POST", "/api/tasks/" + encodeURIComponent(coreCreated.value.id) + "/stop");
    if (stopped.status !== 200) return { ok: false, stage: "core-stop", status: stopped.status };
    const stopDeadline = Date.now() + 30000;
    while (Date.now() < stopDeadline) {
      const observed = await request("GET", "/api/tasks/" + encodeURIComponent(coreCreated.value.id));
      coreTask = observed.value;
      if (coreTask?.status === "cancelled") break;
      if (coreTask?.status === "failed") return { ok: false, stage: "core-cancel", coreStatus: coreTask.status };
      await new Promise((resolve) => setTimeout(resolve, 400));
    }
  }
  return {
    ok: true,
    persisted: { engineVersion: ytDlp.installedVersion, taskEngineId: task.value.engineId, taskEngineVersion: task.value.engineVersion },
    uninstall: { status: removedYtDlp.installationStatus, retainedResult: retainedResult.value.status },
    core: { taskId: coreCreated.value.id, engineId: coreCreated.value.engineId, status: coreTask?.status || "timeout" },
  };
})()
"@
    $second = Invoke-InstalledWebView $desktop $cdpPort $restartExpression
    $artifact.checks.restartAndUninstall = $second
    Require ($second.ok -eq $true) "INSTALLED_RESTART_OR_UNINSTALL_FAILED"
    Require ($second.persisted.engineVersion -eq $installedVersion -and $second.persisted.taskEngineVersion -eq $installedVersion) "TASK_PROVENANCE_NOT_PERSISTED"
    Require ($second.uninstall.status -eq "not_installed") "ENGINE_UNINSTALL_NOT_PERSISTED"
    Require ($second.core.engineId -eq "mediacrawler" -and $second.core.status -in @("waiting_login", "running", "cancelled", "completed")) "CORE_NOT_FUNCTIONAL_AFTER_UNINSTALL"
    Require (-not (Test-Path -LiteralPath $engineVersionRoot)) "ENGINE_FILES_REMAIN_AFTER_UNINSTALL"
    [void](Stop-InstalledDesktop $desktop $backendPid)
    $desktop = $null
    $backendPid = 0

    $artifact.cleanShutdown = $true
    $artifact.automatedPass = $true
    $returnCode = 0
} catch {
    $artifact.failureCode = if ($_.Exception.Message -match "^[A-Z0-9_]+$") { $_.Exception.Message } else { "N07_TAURI_E2E_FAILED" }
    $artifact.failureLocation = [ordered]@{
        exceptionType = $_.Exception.GetType().Name
        scriptLine = [int]$_.InvocationInfo.ScriptLineNumber
    }
    $artifact.automatedPass = $false
} finally {
    if ($desktop -and -not $desktop.HasExited) {
        Stop-Process -Id $desktop.Id -Force -ErrorAction SilentlyContinue
    }
    if ($backendPid -and (Get-Process -Id $backendPid -ErrorAction SilentlyContinue)) {
        Stop-Process -Id $backendPid -Force -ErrorAction SilentlyContinue
    }
    if ($installRoot) {
        $deadline = [DateTime]::UtcNow.AddSeconds(10)
        do {
            $remainingBackends = @(Get-InstalledBackendCandidates $installRoot)
            foreach ($remainingBackend in $remainingBackends) {
                Stop-Process -Id ([int]$remainingBackend.ProcessId) -Force -ErrorAction SilentlyContinue
            }
            if ($remainingBackends.Count) {
                Start-Sleep -Milliseconds 200
            }
        } while ($remainingBackends.Count -and [DateTime]::UtcNow -lt $deadline)
        if (@(Get-InstalledBackendCandidates $installRoot).Count) {
            $cleanupFailureCodes["backend"] = "OWNED_BACKEND_CLEANUP_FAILED"
        }
    }
    if ($environmentBefore.Count) {
        Restore-ProcessEnvironment $environmentBefore
    }
    try {
        $installationCleanup = Remove-OwnedInstallation $uninstallKey $ProductName $installRoot
    } catch {
        $installationCleanup = [ordered]@{
            attempted = $true
            registrationRemoved = $false
            installRootRemoved = $false
        }
        $cleanupFailureCodes["installation"] = if ($_.Exception.Message -match "^[A-Z0-9_]+$") {
            $_.Exception.Message
        } else {
            "OWNED_INSTALL_CLEANUP_FAILED"
        }
    }
    try {
        $dataCleanup = Remove-OwnedTree $appDataBase $appDataBase $ownerMarker $runId
    } catch {
        $dataCleanup = $false
        $cleanupFailureCodes["productData"] = if ($_.Exception.Message -match "^[A-Z0-9_]+$") {
            $_.Exception.Message
        } else {
            "OWNED_PRODUCT_DATA_CLEANUP_FAILED"
        }
    }
    try {
        $profileCleanup = Remove-OwnedTree $webViewProfile $webViewProfile $webViewMarker $runId
    } catch {
        $profileCleanup = $false
        $cleanupFailureCodes["webViewProfile"] = if ($_.Exception.Message -match "^[A-Z0-9_]+$") {
            $_.Exception.Message
        } else {
            "OWNED_WEBVIEW_PROFILE_CLEANUP_FAILED"
        }
    }
    $artifact.cleanup = [ordered]@{
        ownedInstallation = $installationCleanup
        ownedProductDataRemoved = $dataCleanup
        webViewProfileRemoved = $profileCleanup
        port8765Released = (Test-PortReleased 8765)
        failureCodes = $cleanupFailureCodes
    }
    if (
        -not $artifact.cleanShutdown -or
        -not $installationCleanup.registrationRemoved -or
        -not $installationCleanup.installRootRemoved -or
        -not $dataCleanup -or
        -not $profileCleanup -or
        -not $artifact.cleanup.port8765Released
    ) {
        $artifact.automatedPass = $false
        $returnCode = 1
    }
    if (-not (Save-Artifact $artifact)) {
        $artifact.automatedPass = $false
        $returnCode = 1
        [void](Save-Artifact $artifact)
    }
}

Write-Output $artifactPath
exit $returnCode
