[CmdletBinding(DefaultParameterSetName = "Generated")]
param(
    # Supplying a prebuilt installer is an explicit override. The caller must
    # also supply the exact per-run identity embedded in that installer.
    [Parameter(ParameterSetName = "Prebuilt", Mandatory = $true)]
    [ValidateNotNullOrEmpty()]
    [string]$Installer,

    [Parameter(ParameterSetName = "Prebuilt", Mandatory = $true)]
    [ValidatePattern("^MediaCrawler Desktop N07 [a-f0-9]{32}$")]
    [string]$ProductName,

    [Parameter(ParameterSetName = "Prebuilt", Mandatory = $true)]
    [ValidatePattern("^com\.mediacrawler\.desktop\.n07\.[a-f0-9]{32}$")]
    [string]$AppIdentifier,

    [Parameter(ParameterSetName = "Prebuilt", Mandatory = $true)]
    [ValidatePattern("^[a-f0-9]{32}$")]
    [string]$RunId,

    [Parameter(ParameterSetName = "Generated")]
    [Parameter(ParameterSetName = "Prebuilt")]
    [string]$ArtifactRoot
)

<##
Runs the N07 installed-desktop E2E from a normal Windows user process.

By default, this creates a fresh test-only product name and app identifier,
writes a Tauri config overlay into the run artifact directory, and builds an
NSIS installer with that overlay. A supplied -Installer skips that build and
therefore cannot independently establish config-overlay provenance; its
caller-provided identity metadata is recorded as such in artifact.json.
##>

Set-StrictMode -Version Latest
$ErrorActionPreference = "Stop"

$repoRoot = (Resolve-Path -LiteralPath (Join-Path $PSScriptRoot "..")).Path
$artifactBase = [IO.Path]::GetFullPath((Join-Path $repoRoot "data\n07-tauri-installed"))
$stamp = [DateTime]::UtcNow.ToString("yyyyMMddTHHmmssZ")

function Test-PathInside([string]$Root, [string]$Path) {
    $rootFull = [IO.Path]::GetFullPath($Root)
    if (-not $rootFull.EndsWith([IO.Path]::DirectorySeparatorChar)) {
        $rootFull += [IO.Path]::DirectorySeparatorChar
    }
    return [IO.Path]::GetFullPath($Path).StartsWith($rootFull, [StringComparison]::OrdinalIgnoreCase)
}

function New-RunArtifactRoot([string]$RunId, [string]$RequestedRoot) {
    $root = if ([string]::IsNullOrWhiteSpace($RequestedRoot)) {
        Join-Path $artifactBase "$stamp-$RunId"
    } else {
        [IO.Path]::GetFullPath($RequestedRoot)
    }
    if (-not (Test-PathInside $artifactBase $root)) {
        throw "N07 artifact directory must be within data\n07-tauri-installed."
    }
    if (Test-Path -LiteralPath $root) {
        $item = Get-Item -LiteralPath $root -Force -ErrorAction Stop
        if (-not $item.PSIsContainer -or [bool]($item.Attributes -band [IO.FileAttributes]::ReparsePoint)) {
            throw "N07 artifact directory cannot be a reparse point or file."
        }
    }
    New-Item -ItemType Directory -Path $root -Force | Out-Null
    return $root
}

if ($PSCmdlet.ParameterSetName -eq "Generated") {
    $RunId = [Guid]::NewGuid().ToString("N")
    $ProductName = "MediaCrawler Desktop N07 $RunId"
    $AppIdentifier = "com.mediacrawler.desktop.n07.$RunId"
} else {
    if (
        $ProductName -ne "MediaCrawler Desktop N07 $RunId" -or
        $AppIdentifier -ne "com.mediacrawler.desktop.n07.$RunId"
    ) {
        throw "Prebuilt N07 installer identity metadata must exactly match its run ID."
    }
}

$artifactRoot = New-RunArtifactRoot $RunId $ArtifactRoot
$identitySource = "prebuilt-installer-metadata"
$overlayPath = $null

if ($PSCmdlet.ParameterSetName -eq "Generated") {
    $overlayPath = Join-Path $artifactRoot "tauri-n07-identity-overlay.json"
    $overlay = [ordered]@{
        productName = $ProductName
        identifier = $AppIdentifier
    }
    [IO.File]::WriteAllText(
        $overlayPath,
        ($overlay | ConvertTo-Json -Depth 4),
        [Text.UTF8Encoding]::new($false)
    )

    $desktopRoot = Join-Path $repoRoot "desktop"
    $installerDirectory = Join-Path $desktopRoot "src-tauri\target\release\bundle\nsis"
    Push-Location $desktopRoot
    try {
        & npm run tauri build -- --bundles nsis --ci --config $overlayPath
        if ($LASTEXITCODE -ne 0) {
            throw "N07 isolated Tauri build failed with exit code $LASTEXITCODE."
        }
    } finally {
        Pop-Location
    }
    $installerItem = Get-ChildItem -LiteralPath $installerDirectory -File |
        Where-Object {
            $_.Name -like ($ProductName + "_*-setup.exe")
        } |
        Sort-Object LastWriteTimeUtc -Descending |
        Select-Object -First 1
    if (-not $installerItem) {
        throw "N07 isolated Tauri installer was not created for the generated identity."
    }
    $Installer = $installerItem.FullName
    $identitySource = "generated-config-overlay"
} else {
    $Installer = [IO.Path]::GetFullPath($Installer)
}

$harnessArguments = @{
    Installer = $Installer
    ProductName = $ProductName
    AppIdentifier = $AppIdentifier
    RunId = $RunId
    IdentitySource = $identitySource
    ArtifactRoot = $artifactRoot
}
if ($overlayPath) {
    $harnessArguments.ConfigOverlayPath = $overlayPath
}
& (Join-Path $PSScriptRoot "n07_tauri_installed_e2e.ps1") @harnessArguments
exit $LASTEXITCODE
