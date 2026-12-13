[CmdletBinding()]
param(
    [string]$EngineRoot = "",
    [string]$TargetTriple = "x86_64-pc-windows-msvc",
    [switch]$VerifyOnly
)

$ErrorActionPreference = "Stop"
$repoRoot = (Resolve-Path -LiteralPath (Join-Path $PSScriptRoot "..")).Path
$engineRoot = if ($EngineRoot) {
    (Resolve-Path -LiteralPath $EngineRoot).Path
} else {
    (Resolve-Path -LiteralPath (Join-Path $repoRoot "vendor\mediacrawler")).Path
}
$packagingProject = Join-Path $repoRoot "packaging"
$packagingEnvironment = Join-Path $repoRoot "build\packaging-venv"
$packagingPython = Join-Path $packagingEnvironment "Scripts\python.exe"
$workRoot = Join-Path $repoRoot "build\pyinstaller"
$distRoot = Join-Path $repoRoot "dist"
$backendDist = Join-Path $distRoot "backend"
$engineStage = Join-Path $repoRoot "build\packaging\engine"
$entry = Join-Path $repoRoot "scripts\backend_sidecar.py"
$executable = Join-Path $backendDist "backend.exe"
$tauriBinary = Join-Path $repoRoot "desktop\src-tauri\binaries\backend-$TargetTriple.exe"
$kuaishouGraphql = Join-Path $engineRoot "media_platform\kuaishou\graphql"
$kuaishouGraphqlFiles = @(Get-ChildItem -LiteralPath $kuaishouGraphql -Filter "*.graphql" -File | Sort-Object Name)

function Reset-BuildDirectory([string]$Path, [string[]]$AllowedPaths) {
    $fullPath = [IO.Path]::GetFullPath($Path)
    $rootPrefix = $repoRoot.TrimEnd('\') + '\'
    $allowed = @($AllowedPaths | ForEach-Object { [IO.Path]::GetFullPath($_) })
    if (
        -not $fullPath.StartsWith($rootPrefix, [StringComparison]::OrdinalIgnoreCase) `
        -or $allowed -notcontains $fullPath
    ) {
        throw "Refusing to clean unexpected build directory: $fullPath"
    }
    if (Test-Path -LiteralPath $fullPath) {
        Remove-Item -LiteralPath $fullPath -Recurse -Force
    }
    New-Item -ItemType Directory -Force -Path $fullPath | Out-Null
}

function Get-SourceTreeDigest([string]$Root, [string[]]$ExcludedDirectories) {
    $directories = [System.Collections.Generic.Stack[string]]::new()
    $directories.Push($Root)
    $files = @(while ($directories.Count -gt 0) {
        foreach ($item in Get-ChildItem -LiteralPath $directories.Pop()) {
            if ($ExcludedDirectories -contains $item.Name) { continue }
            if ($item.PSIsContainer) {
                if (-not ($item.Attributes -band [IO.FileAttributes]::ReparsePoint)) {
                    $directories.Push($item.FullName)
                }
            } else {
                $item
            }
        }
    })
    $entries = [string[]]@($files | ForEach-Object {
        $relativePath = $_.FullName.Substring($Root.Length + 1).Replace('\', '/')
        $fileHash = (Get-FileHash -Algorithm SHA256 -LiteralPath $_.FullName).Hash.ToLowerInvariant()
        "$relativePath`0$fileHash`n"
    })
    [Array]::Sort($entries, [StringComparer]::Ordinal)
    $hasher = [System.Security.Cryptography.SHA256]::Create()
    foreach ($entry in $entries) {
        $line = [System.Text.Encoding]::UTF8.GetBytes($entry)
        [void]$hasher.TransformBlock($line, 0, $line.Length, $line, 0)
    }
    [void]$hasher.TransformFinalBlock([byte[]]::new(0), 0, 0)
    [pscustomobject]@{
        Files = $files
        Hash = ([BitConverter]::ToString($hasher.Hash)).Replace("-", "").ToLowerInvariant()
    }
}

if (-not (Test-Path -LiteralPath (Join-Path $packagingProject "uv.lock") -PathType Leaf)) {
    throw "Locked packaging project not found: $packagingProject"
}
if ($kuaishouGraphqlFiles.Count -ne 7 -or @($kuaishouGraphqlFiles | Where-Object Length -eq 0).Count -gt 0) {
    throw "Kuaishou GraphQL resources are incomplete: $kuaishouGraphql"
}

$approvedHashes = [ordered]@{
    "cmd_arg\arg.py" = "5FF0F357CF6A05DD26DA8683290EFE7489C16972B27F8B3F0B9872C436E434BB"
    "tools\cdp_browser.py" = "2532E26AAA52EB6F89506641DAB3A581BB7CD99DBA74EBC045CB35970E80143D"
    "media_platform\xhs\core.py" = "0F2C24AB3F4ABB5A6469420A6268A0C67D2C054339D8E06E1811DE06CA53451D"
    "tests\test_api_limits.py" = "67F06187C839F25B6E92D720540E144BA23AC84D08A9DF26DE761242D3D4A78B"
    "tests\test_cdp_browser.py" = "440EC0F127B09115E6289EB71DAB5F5668BBC92334928155416720A58EA97E00"
    "tests\test_xhs_core_access_error.py" = "8B5F7D9CC07D9A9FFEBCF45EBC9285E4A82A45E45843F3AC30D8B8D3ACBF0671"
    "media_platform\tieba\client.py" = "DB8F4FB68E738448F4E387DF21FFD59A1E4CFCD009775FBC52A4F58A4A5D5136"
    "tests\test_tieba_client_pagination.py" = "05B77717A0316F05D9FB532C320E39C6398123D781AE277CFBFCF586EC334232"
    "media_platform\zhihu\client.py" = "1275C6D1E96BEC63EF42A62EB6906B868C295DBB2FE0943768CB3AE251FA9D6F"
    "media_platform\zhihu\core.py" = "8CF118572F2E7C5549AED85FD47AE4CABFB21F33870C182F8A741492A798EC41"
    "media_platform\kuaishou\graphql.py" = "40B395185FE72BC08F2C6EDBF35F2B7951DD1D1A057F9686AC920F61129594C9"
    "media_platform\bilibili\login.py" = "07E8CD27EAC372AED78FD205ADA60A702D3D07393735F36E43CD121DE5CA2818"
    "tools\crawler_util.py" = "A14CFE26B96E6CD108EC53046BF5B4E888521AD2FDCB45F2099DE2655015A714"
}
foreach ($relativePath in $approvedHashes.Keys) {
    $actual = (Get-FileHash -Algorithm SHA256 -LiteralPath (Join-Path $engineRoot $relativePath)).Hash
    if ($actual -ne $approvedHashes[$relativePath]) {
        throw "Unapproved MediaCrawler source state: $relativePath"
    }
}

$approvedSourceTreeHash = "7df226ac3688e857e34f35d9986ef4c4797c9897cce352206205e0a4d9af2c3e"
$excludedSourceDirectories = @(
    ".git", ".playwright-browsers", ".pytest_cache", ".venv", "__pycache__",
    "browser_data", "build", "data", "dist", "node_modules"
)
$engineSource = Get-SourceTreeDigest $engineRoot $excludedSourceDirectories
$sourceFiles = $engineSource.Files
$treeHash = $engineSource.Hash
if ($treeHash -ne $approvedSourceTreeHash) {
    throw "Unapproved MediaCrawler source tree: $treeHash"
}
& uv lock --check --project $packagingProject --quiet
if ($LASTEXITCODE -ne 0) {
    throw "Packaging dependency lock does not match its project definition."
}
if ($VerifyOnly) {
    Write-Output $treeHash
    return
}

$productExcludedDirectories = @(
    ".git", ".pytest_cache", ".venv", "__pycache__", "binaries", "build", "dist",
    "node_modules", "target", "data", "artifacts", "browser_data", "browser_profiles"
)
$productSource = Get-SourceTreeDigest $repoRoot $productExcludedDirectories
$allowedBuildDirectories = @($packagingEnvironment, $workRoot, $backendDist, $engineStage)
Reset-BuildDirectory $packagingEnvironment $allowedBuildDirectories
Reset-BuildDirectory $workRoot $allowedBuildDirectories
Reset-BuildDirectory $backendDist $allowedBuildDirectories
Reset-BuildDirectory $engineStage $allowedBuildDirectories

$previousPackagingEnvironment = $env:UV_PROJECT_ENVIRONMENT
$env:UV_PROJECT_ENVIRONMENT = $packagingEnvironment
try {
    & uv sync --frozen --project $packagingProject --no-install-local
    if ($LASTEXITCODE -ne 0) {
        throw "Locked packaging environment creation failed with exit code $LASTEXITCODE."
    }
} finally {
    if ($null -eq $previousPackagingEnvironment) {
        Remove-Item Env:UV_PROJECT_ENVIRONMENT -ErrorAction SilentlyContinue
    } else {
        $env:UV_PROJECT_ENVIRONMENT = $previousPackagingEnvironment
    }
}
& uv pip check --python $packagingPython
if ($LASTEXITCODE -ne 0) {
    throw "Packaging environment dependency check failed with exit code $LASTEXITCODE."
}

Push-Location $repoRoot
$previousBytecodeSetting = $env:PYTHONDONTWRITEBYTECODE
$env:PYTHONDONTWRITEBYTECODE = "1"
try {
    & $packagingPython -m PyInstaller `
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
        --paths $engineRoot `
        --hidden-import main `
        --add-data "$kuaishouGraphql;media_platform/kuaishou/graphql" `
        --collect-all playwright `
        --collect-all crawl4ai `
        --collect-all tzdata `
        $entry
    if ($LASTEXITCODE -ne 0) {
        throw "PyInstaller build failed with exit code $LASTEXITCODE."
    }
} finally {
    $env:PYTHONDONTWRITEBYTECODE = $previousBytecodeSetting
    Pop-Location
}

if (-not (Test-Path -LiteralPath $executable -PathType Leaf)) {
    throw "Backend executable was not created: $executable"
}
$packagedGraphql = Join-Path $distRoot "backend\_internal\media_platform\kuaishou\graphql"
$packagedGraphqlFiles = @(Get-ChildItem -LiteralPath $packagedGraphql -Filter "*.graphql" -File | Sort-Object Name)
if (
    $packagedGraphqlFiles.Count -ne 7 `
    -or @($packagedGraphqlFiles | Where-Object Length -eq 0).Count -gt 0 `
    -or (Compare-Object $kuaishouGraphqlFiles.Name $packagedGraphqlFiles.Name)
) {
    throw "Packaged Kuaishou GraphQL resources are incomplete: $packagedGraphql"
}

$packageJson = (& uv pip list --python $packagingPython --format json | Out-String)
$parsedPackages = $packageJson | ConvertFrom-Json
$packages = @($parsedPackages | Sort-Object name | ForEach-Object {
    [ordered]@{ name = $_.name; version = $_.version }
})
$resources = @(
    [ordered]@{
        path = "engine/crawl4ai-LICENSE.txt"
        sha256 = (Get-FileHash -Algorithm SHA256 -LiteralPath (Join-Path $repoRoot "runtime\crawl4ai-LICENSE.txt")).Hash.ToLowerInvariant()
    }
    [ordered]@{
        path = "engine/LICENSE"
        sha256 = (Get-FileHash -Algorithm SHA256 -LiteralPath (Join-Path $engineRoot "LICENSE")).Hash.ToLowerInvariant()
    }
)
$resources += @(Get-ChildItem -LiteralPath (Join-Path $engineRoot "libs") -File | Sort-Object Name | ForEach-Object {
    [ordered]@{
        path = "engine/libs/$($_.Name)"
        sha256 = (Get-FileHash -Algorithm SHA256 -LiteralPath $_.FullName).Hash.ToLowerInvariant()
    }
})
$resources += @($packagedGraphqlFiles | ForEach-Object {
    [ordered]@{
        path = "_internal/media_platform/kuaishou/graphql/$($_.Name)"
        sha256 = (Get-FileHash -Algorithm SHA256 -LiteralPath $_.FullName).Hash.ToLowerInvariant()
    }
})
$resources = @($resources | Sort-Object { $_.path })
$approvedFiles = @($approvedHashes.GetEnumerator() | ForEach-Object {
    [ordered]@{ path = $_.Key.Replace('\', '/'); sha256 = $_.Value.ToLowerInvariant() }
})
$manifest = [ordered]@{
    schemaVersion = 2
    source = "vendor/mediacrawler"
    version = "sha256:$treeHash"
    sourceFileCount = $sourceFiles.Count
    sourceTreeSha256 = $treeHash
    productSourceFileCount = $productSource.Files.Count
    productSourceTreeSha256 = $productSource.Hash
    dependencyLockSha256 = (Get-FileHash -Algorithm SHA256 -LiteralPath (Join-Path $packagingProject "uv.lock")).Hash.ToLowerInvariant()
    pythonVersion = (& $packagingPython -c "import platform; print(platform.python_version())")
    pyinstallerVersion = ($packages | Where-Object { $_.name -eq "pyinstaller" }).version
    packages = $packages
    resources = $resources
    platformConfiguration = "embedded in backend sidecar"
    approvedPatch = "XHS_BROWSER_001 + TIEBA_SEARCH_001 + ZHIHU_LOG_001 + KUAISHOU_GRAPHQL_001 + BILI_LOGIN_001 + QR_IMAGE_SRC_001 + MANAGED_SESSION_001"
    approvedFiles = $approvedFiles
}

$engineStages = @(
    (Join-Path $backendDist "engine"),
    $engineStage
)
foreach ($stage in $engineStages) {
    Reset-BuildDirectory $stage @($engineStages)
    New-Item -ItemType Directory -Force -Path (Join-Path $stage "libs") | Out-Null
    Copy-Item -LiteralPath (Join-Path $engineRoot "LICENSE") -Destination (Join-Path $stage "LICENSE") -Force
    Copy-Item -LiteralPath (Join-Path $repoRoot "runtime\crawl4ai-LICENSE.txt") -Destination (Join-Path $stage "crawl4ai-LICENSE.txt") -Force
    Get-ChildItem -LiteralPath (Join-Path $engineRoot "libs") -File | Copy-Item -Destination (Join-Path $stage "libs") -Force
    $manifest | ConvertTo-Json -Depth 6 | Set-Content -LiteralPath (Join-Path $stage "runtime-manifest.json") -Encoding utf8
}

foreach ($resource in $resources) {
    $packagedPath = Join-Path $backendDist $resource.path.Replace('/', '\')
    if (
        -not (Test-Path -LiteralPath $packagedPath -PathType Leaf) `
        -or (Get-FileHash -Algorithm SHA256 -LiteralPath $packagedPath).Hash.ToLowerInvariant() -ne $resource.sha256
    ) {
        throw "Packaged resource hash mismatch: $($resource.path)"
    }
}

New-Item -ItemType Directory -Force -Path (Split-Path -Parent $tauriBinary) | Out-Null
Copy-Item -LiteralPath $executable -Destination $tauriBinary -Force

Write-Output $executable
