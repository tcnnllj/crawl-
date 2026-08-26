[CmdletBinding()]
param()

$ErrorActionPreference = "Stop"
$repoRoot = (Resolve-Path -LiteralPath (Join-Path $PSScriptRoot "..")).Path
$registry = "HKCU:\Software\Microsoft\Windows\CurrentVersion\Uninstall\MediaCrawler Desktop"
$installed = Get-ItemProperty -LiteralPath $registry
$installRoot = $installed.InstallLocation.Trim('"')
$expectedRoot = [System.IO.Path]::GetFullPath((Join-Path $env:LOCALAPPDATA "MediaCrawler Desktop"))
if ([System.IO.Path]::GetFullPath($installRoot).TrimEnd('\') -ne $expectedRoot.TrimEnd('\')) {
    throw "Unexpected install directory: $installRoot"
}
$uninstaller = Join-Path $installRoot "uninstall.exe"
$dataRoot = Join-Path $env:LOCALAPPDATA "com.mediacrawler.desktop\data"

function Get-TreeState([string]$Root) {
    $files = @(Get-ChildItem -LiteralPath $Root -Recurse -File | Sort-Object FullName)
    $hasher = [System.Security.Cryptography.SHA256]::Create()
    try {
        foreach ($file in $files) {
            $relative = $file.FullName.Substring($Root.Length + 1).Replace('\', '/')
            $hash = (Get-FileHash -Algorithm SHA256 -LiteralPath $file.FullName).Hash.ToLowerInvariant()
            $line = [System.Text.Encoding]::UTF8.GetBytes("$relative`0$hash`n")
            [void]$hasher.TransformBlock($line, 0, $line.Length, $line, 0)
        }
        [void]$hasher.TransformFinalBlock([byte[]]::new(0), 0, 0)
        $treeHash = ([BitConverter]::ToString($hasher.Hash)).Replace("-", "").ToLowerInvariant()
    } finally {
        $hasher.Dispose()
    }
    [pscustomobject]@{
        Files = $files.Count
        Bytes = ($files | Measure-Object Length -Sum).Sum
        Sha256 = $treeHash
    }
}

$before = Get-TreeState $dataRoot
$before | ConvertTo-Json | Set-Content -LiteralPath (Join-Path $repoRoot "build\appdata-before-uninstall.json") -Encoding utf8
$process = Start-Process -FilePath $uninstaller -ArgumentList "/S" -Wait -PassThru -WindowStyle Hidden
if ($process.ExitCode -ne 0) {
    throw "Uninstaller failed with exit code $($process.ExitCode)."
}
Start-Sleep -Seconds 2
$after = Get-TreeState $dataRoot
$startMenu = Join-Path $env:APPDATA "Microsoft\Windows\Start Menu\Programs\MediaCrawler Desktop.lnk"
$desktopShortcut = Join-Path ([Environment]::GetFolderPath("Desktop")) "MediaCrawler Desktop.lnk"
$result = [pscustomobject]@{
    UninstallerExit = $process.ExitCode
    InstallDirExists = Test-Path -LiteralPath $installRoot
    RegistryExists = Test-Path -LiteralPath $registry
    StartMenuShortcut = Test-Path -LiteralPath $startMenu
    DesktopShortcut = Test-Path -LiteralPath $desktopShortcut
    DataRootExists = Test-Path -LiteralPath $dataRoot
    BeforeFiles = $before.Files
    AfterFiles = $after.Files
    BeforeBytes = $before.Bytes
    AfterBytes = $after.Bytes
    BeforeSha256 = $before.Sha256
    AfterSha256 = $after.Sha256
    DataPreserved = $before.Sha256 -eq $after.Sha256
}
$result | ConvertTo-Json -Compress
if ($result.InstallDirExists -or $result.RegistryExists -or $result.StartMenuShortcut -or
    $result.DesktopShortcut -or -not $result.DataPreserved) {
    throw "Uninstall cleanup or user-data retention failed."
}
