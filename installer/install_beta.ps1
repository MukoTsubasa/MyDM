param(
    [string]$ReleaseDir = (Join-Path $env:LOCALAPPDATA "MyDM\releases"),
    [string]$Version = "",
    [switch]$SkipHost,
    [switch]$NoStart
)

$ErrorActionPreference = "Stop"
$manifestPath = Join-Path $ReleaseDir "latest.json"
if (-not (Test-Path -LiteralPath $manifestPath)) {
    throw "No release manifest at $manifestPath. Build a release first."
}
$manifest = Get-Content -LiteralPath $manifestPath -Raw | ConvertFrom-Json
if (-not $Version) { $Version = $manifest.version }

$zip = Join-Path $ReleaseDir "MyDM-$Version.zip"
$updaterSource = Join-Path $ReleaseDir "tools\MyDMUpdater.exe"
if (-not (Test-Path -LiteralPath $zip)) { throw "Package not found: $zip" }
if (-not (Test-Path -LiteralPath $updaterSource)) { throw "Updater not found: $updaterSource" }

$install = Join-Path $env:LOCALAPPDATA "Programs\MyDM"
$backups = Join-Path $env:LOCALAPPDATA "MyDM\backups"
$updaterDir = Join-Path $env:LOCALAPPDATA "MyDM\updater"
$staging = Join-Path $env:TEMP "mydm-install-$Version"

if (Test-Path -LiteralPath $staging) { Remove-Item -LiteralPath $staging -Recurse -Force }
New-Item -ItemType Directory -Force -Path $staging | Out-Null
Expand-Archive -LiteralPath $zip -DestinationPath $staging -Force

if (Test-Path -LiteralPath $install) {
    New-Item -ItemType Directory -Force -Path $backups | Out-Null
    $backup = Join-Path $backups "before-install-$(Get-Date -Format yyyyMMdd-HHmmss)"
    Copy-Item -Path (Join-Path $install "*") -Destination $backup -Recurse -Force
    Write-Host "Previous build copied to $backup"
}

Stop-Process -Name MyDM, MyDMHost -Force -ErrorAction SilentlyContinue
Start-Sleep -Seconds 1

New-Item -ItemType Directory -Force -Path $install | Out-Null
Copy-Item -Path (Join-Path $staging "*") -Destination $install -Recurse -Force

New-Item -ItemType Directory -Force -Path $updaterDir | Out-Null
Copy-Item -LiteralPath $updaterSource -Destination (Join-Path $updaterDir "MyDMUpdater.exe") -Force

$shortcutPath = Join-Path ([Environment]::GetFolderPath("DesktopDirectory")) "MyDM.lnk"
$shell = New-Object -ComObject WScript.Shell
$shortcut = $shell.CreateShortcut($shortcutPath)
$shortcut.TargetPath = Join-Path $install "MyDM.exe"
$shortcut.WorkingDirectory = $install
$shortcut.Description = "MyDM $Version beta"
$shortcut.Save()

if (-not $SkipHost) {
    $hostExe = Join-Path $install "MyDMHost.exe"
    if (Test-Path -LiteralPath $hostExe) {
        & (Join-Path $PSScriptRoot "register_host.ps1") -HostExe $hostExe
    }
}

Write-Host "Installed MyDM $Version to $install"
if (-not $NoStart) {
    Start-Process -FilePath (Join-Path $install "MyDM.exe")
}
