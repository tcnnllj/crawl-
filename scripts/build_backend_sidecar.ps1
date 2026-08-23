[CmdletBinding()]
param()

$ErrorActionPreference = "Stop"
$repoRoot = (Resolve-Path -LiteralPath (Join-Path $PSScriptRoot "..")).Path
$workRoot = Join-Path $repoRoot "build\pyinstaller"
$distRoot = Join-Path $repoRoot "dist"
$entry = Join-Path $repoRoot "scripts\backend_sidecar.py"
$executable = Join-Path $distRoot "backend\backend.exe"

New-Item -ItemType Directory -Force -Path $workRoot | Out-Null

Push-Location $repoRoot
try {
    & uv run --frozen python -m PyInstaller `
        --noconfirm `
        --clean `
        --onedir `
        --console `
        --name backend `
        --contents-directory _internal `
        --distpath $distRoot `
        --workpath $workRoot `
        --specpath $workRoot `
        --paths $repoRoot `
        $entry
    if ($LASTEXITCODE -ne 0) {
        throw "PyInstaller build failed with exit code $LASTEXITCODE."
    }
} finally {
    Pop-Location
}

if (-not (Test-Path -LiteralPath $executable -PathType Leaf)) {
    throw "Backend executable was not created: $executable"
}

Write-Output $executable
