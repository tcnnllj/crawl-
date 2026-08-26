[CmdletBinding()]
param()

$ErrorActionPreference = "Stop"
$repoRoot = (Resolve-Path -LiteralPath (Join-Path $PSScriptRoot "..")).Path
$desktopRoot = Join-Path $repoRoot "desktop"

& (Join-Path $PSScriptRoot "build_backend_sidecar.ps1") | Out-Host

Push-Location $desktopRoot
try {
    & npm run tauri build -- --bundles nsis --ci
    if ($LASTEXITCODE -ne 0) {
        throw "Tauri NSIS build failed with exit code $LASTEXITCODE."
    }
} finally {
    Pop-Location
}

$installer = Get-ChildItem -LiteralPath (Join-Path $desktopRoot "src-tauri\target\release\bundle\nsis") `
    -Filter "*-setup.exe" -File | Sort-Object LastWriteTimeUtc -Descending | Select-Object -First 1
if (-not $installer) {
    throw "Tauri NSIS installer was not created."
}

Write-Output $installer.FullName
