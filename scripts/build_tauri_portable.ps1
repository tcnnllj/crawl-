[CmdletBinding()]
param()

$ErrorActionPreference = "Stop"
$repoRoot = (Resolve-Path -LiteralPath (Join-Path $PSScriptRoot "..")).Path
$desktopRoot = Join-Path $repoRoot "desktop"
$tauriRoot = Join-Path $desktopRoot "src-tauri"
$portableRoot = Join-Path $repoRoot "dist\desktop"

function Reset-PortableDirectory([string]$Path) {
    $fullPath = [IO.Path]::GetFullPath($Path)
    $expected = [IO.Path]::GetFullPath((Join-Path $repoRoot "dist\desktop"))
    $rootPrefix = $repoRoot.TrimEnd('\') + '\'
    if (
        -not $fullPath.StartsWith($rootPrefix, [StringComparison]::OrdinalIgnoreCase) `
        -or $fullPath -ne $expected
    ) {
        throw "Refusing to clean unexpected portable directory: $fullPath"
    }
    if (Test-Path -LiteralPath $fullPath) {
        Remove-Item -LiteralPath $fullPath -Recurse -Force
    }
    New-Item -ItemType Directory -Force -Path $fullPath | Out-Null
}

& (Join-Path $PSScriptRoot "build_backend_sidecar.ps1") | Out-Host

Push-Location $desktopRoot
try {
    & npm run build
    if ($LASTEXITCODE -ne 0) {
        throw "Frontend build failed with exit code $LASTEXITCODE."
    }
} finally {
    Pop-Location
}

Push-Location $tauriRoot
try {
    & cargo build --release
    if ($LASTEXITCODE -ne 0) {
        throw "Tauri release build failed with exit code $LASTEXITCODE."
    }
} finally {
    Pop-Location
}

Reset-PortableDirectory $portableRoot
Copy-Item -LiteralPath (Join-Path $tauriRoot "target\release\mediacrawler-desktop.exe") -Destination $portableRoot -Force
Copy-Item -LiteralPath (Join-Path $repoRoot "dist\backend\backend.exe") -Destination $portableRoot -Force
Copy-Item -LiteralPath (Join-Path $repoRoot "dist\backend\_internal") -Destination $portableRoot -Recurse -Force
Copy-Item -LiteralPath (Join-Path $repoRoot "build\packaging\engine") -Destination $portableRoot -Recurse -Force

Write-Output (Join-Path $portableRoot "mediacrawler-desktop.exe")
