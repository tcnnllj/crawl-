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
    (Resolve-Path -LiteralPath (Join-Path $repoRoot "..\MediaCrawler-main")).Path
}
$engineSitePackages = Join-Path $engineRoot ".venv\Lib\site-packages"
$workRoot = Join-Path $repoRoot "build\pyinstaller"
$distRoot = Join-Path $repoRoot "dist"
$entry = Join-Path $repoRoot "scripts\backend_sidecar.py"
$executable = Join-Path $distRoot "backend\backend.exe"
$tauriBinary = Join-Path $repoRoot "desktop\src-tauri\binaries\backend-$TargetTriple.exe"
$kuaishouGraphql = Join-Path $engineRoot "media_platform\kuaishou\graphql"
$kuaishouGraphqlFiles = @(Get-ChildItem -LiteralPath $kuaishouGraphql -Filter "*.graphql" -File | Sort-Object Name)

if (-not (Test-Path -LiteralPath $engineSitePackages -PathType Container)) {
    throw "MediaCrawler dependency environment not found: $engineSitePackages"
}
if ($kuaishouGraphqlFiles.Count -ne 7 -or @($kuaishouGraphqlFiles | Where-Object Length -eq 0).Count -gt 0) {
    throw "Kuaishou GraphQL resources are incomplete: $kuaishouGraphql"
}

$approvedHashes = [ordered]@{
    "cmd_arg\arg.py" = "5FF0F357CF6A05DD26DA8683290EFE7489C16972B27F8B3F0B9872C436E434BB"
    "tools\cdp_browser.py" = "7281DF1EEDC60E1E59A69B7C1A27EFB47A12BAF921B9CEF6C72531240FA138E1"
    "media_platform\xhs\core.py" = "899385C34CE5C302F3494C3CFB0240CC9B44937746190202B797C00D293A8B0E"
    "tests\test_api_limits.py" = "67F06187C839F25B6E92D720540E144BA23AC84D08A9DF26DE761242D3D4A78B"
    "tests\test_cdp_browser.py" = "440EC0F127B09115E6289EB71DAB5F5668BBC92334928155416720A58EA97E00"
    "tests\test_xhs_core_access_error.py" = "8B5F7D9CC07D9A9FFEBCF45EBC9285E4A82A45E45843F3AC30D8B8D3ACBF0671"
    "media_platform\tieba\client.py" = "DB8F4FB68E738448F4E387DF21FFD59A1E4CFCD009775FBC52A4F58A4A5D5136"
    "tests\test_tieba_client_pagination.py" = "05B77717A0316F05D9FB532C320E39C6398123D781AE277CFBFCF586EC334232"
    "media_platform\zhihu\client.py" = "1275C6D1E96BEC63EF42A62EB6906B868C295DBB2FE0943768CB3AE251FA9D6F"
    "media_platform\zhihu\core.py" = "B70ECFF7DF6738A345D6CE131E2A9816D87890433FA3D7B593338462E26619BD"
    "media_platform\kuaishou\graphql.py" = "40B395185FE72BC08F2C6EDBF35F2B7951DD1D1A057F9686AC920F61129594C9"
}
foreach ($relativePath in $approvedHashes.Keys) {
    $actual = (Get-FileHash -Algorithm SHA256 -LiteralPath (Join-Path $engineRoot $relativePath)).Hash
    if ($actual -ne $approvedHashes[$relativePath]) {
        throw "Unapproved MediaCrawler source state: $relativePath"
    }
}

$approvedSourceTreeHash = "f139aa074da7c986e84752c50bb1a88a7f8fb83509fd17c398bbc99add59cb81"
$excludedSourceDirectories = @(
    ".git", ".playwright-browsers", ".pytest_cache", ".venv", "__pycache__",
    "browser_data", "build", "data", "dist", "node_modules"
)
$sourceFiles = @(Get-ChildItem -LiteralPath $engineRoot -Recurse -File | Where-Object {
    $relativePath = $_.FullName.Substring($engineRoot.Length + 1)
    $parts = $relativePath -split '[\\/]'
    -not ($parts | Where-Object { $excludedSourceDirectories -contains $_ })
})
$sourceEntries = [string[]]@($sourceFiles | ForEach-Object {
    $relativePath = $_.FullName.Substring($engineRoot.Length + 1).Replace('\', '/')
    $fileHash = (Get-FileHash -Algorithm SHA256 -LiteralPath $_.FullName).Hash.ToLowerInvariant()
    "$relativePath`0$fileHash`n"
})
[Array]::Sort($sourceEntries, [StringComparer]::Ordinal)
$treeHasher = [System.Security.Cryptography.SHA256]::Create()
foreach ($sourceTreeEntry in $sourceEntries) {
    $line = [System.Text.Encoding]::UTF8.GetBytes($sourceTreeEntry)
    [void]$treeHasher.TransformBlock($line, 0, $line.Length, $line, 0)
}
[void]$treeHasher.TransformFinalBlock([byte[]]::new(0), 0, 0)
$treeHash = ([BitConverter]::ToString($treeHasher.Hash)).Replace("-", "").ToLowerInvariant()
if ($treeHash -ne $approvedSourceTreeHash) {
    throw "Unapproved MediaCrawler source tree: $treeHash"
}
if ($VerifyOnly) {
    Write-Output $treeHash
    return
}

New-Item -ItemType Directory -Force -Path $workRoot | Out-Null

Push-Location $repoRoot
$previousBytecodeSetting = $env:PYTHONDONTWRITEBYTECODE
$env:PYTHONDONTWRITEBYTECODE = "1"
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
        --paths $engineRoot `
        --paths $engineSitePackages `
        --hidden-import main `
        --add-data "$kuaishouGraphql;media_platform/kuaishou/graphql" `
        --collect-all playwright `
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

$manifest = [ordered]@{
    schemaVersion = 1
    source = "MediaCrawler-main"
    sourceFileCount = $sourceFiles.Count
    sourceTreeSha256 = $treeHash
    platformConfiguration = "embedded in backend sidecar"
    approvedPatch = "XHS_BROWSER_001 + TIEBA_SEARCH_001 + ZHIHU_LOG_001 + KUAISHOU_GRAPHQL_001"
}

$engineStages = @(
    (Join-Path $distRoot "backend\engine"),
    (Join-Path $repoRoot "build\packaging\engine")
)
foreach ($stage in $engineStages) {
    New-Item -ItemType Directory -Force -Path (Join-Path $stage "libs") | Out-Null
    Copy-Item -LiteralPath (Join-Path $engineRoot "LICENSE") -Destination (Join-Path $stage "LICENSE") -Force
    Get-ChildItem -LiteralPath (Join-Path $engineRoot "libs") -File | Copy-Item -Destination (Join-Path $stage "libs") -Force
    $manifest | ConvertTo-Json | Set-Content -LiteralPath (Join-Path $stage "runtime-manifest.json") -Encoding utf8
}

New-Item -ItemType Directory -Force -Path (Split-Path -Parent $tauriBinary) | Out-Null
Copy-Item -LiteralPath $executable -Destination $tauriBinary -Force

Write-Output $executable
