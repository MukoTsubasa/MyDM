param(
    [string] $RegistryRoot = "HKCU:\Software\Microsoft\Windows\CurrentVersion\Uninstall\MyDMBetaNative",
    [switch] $StopProcesses,
    [switch] $Full,
    [switch] $WhatIf
)
$ErrorActionPreference = "Stop"

function Invoke-Step {
    param([string] $Description, [scriptblock] $Action)
    if ($WhatIf) { Write-Host "What if: $Description" } else { & $Action }
}

$appData = if ($env:APPDATA) { $env:APPDATA } else { Join-Path $env:USERPROFILE "AppData\Roaming" }
$localData = if ($env:LOCALAPPDATA) { $env:LOCALAPPDATA } else { Join-Path $env:USERPROFILE "AppData\Local" }
$userProfile = if ($env:USERPROFILE) { $env:USERPROFILE } else { [Environment]::GetFolderPath("UserProfile") }

if (-not (Test-Path -LiteralPath $RegistryRoot)) {
    Write-Host "No MyDM entry at $RegistryRoot; nothing to uninstall."
    exit 0
}
$recorded = (Get-ItemProperty -LiteralPath $RegistryRoot -Name "InstallLocation" `
    -ErrorAction SilentlyContinue).InstallLocation
if (-not $recorded) { throw "Registry entry has no InstallLocation: $RegistryRoot" }
$installFull = [IO.Path]::GetFullPath($recorded)
$driveRoot = [IO.Path]::GetPathRoot($installFull)
if ($installFull -eq $driveRoot) { throw "Refusing to remove a drive root: $installFull" }
# Only ever delete the recorded install directory, never a user-data/protected root.
$protected = @(
    [IO.Path]::GetFullPath($appData),
    [IO.Path]::GetFullPath($localData),
    [IO.Path]::GetFullPath($userProfile),
    [IO.Path]::GetFullPath((Join-Path $appData "MyDM")),
    [IO.Path]::GetFullPath((Join-Path $localData "MyDM"))
)
if ($protected -contains $installFull) {
    throw "Refusing to remove a protected folder: $installFull"
}
$exe = Join-Path $installFull "MyDM.exe"
$configDir = Join-Path $appData "MyDM"
$nativeDb = Join-Path (Join-Path $localData "MyDM") "native-preview.sqlite3"
$myPath = [IO.Path]::GetFullPath($MyInvocation.MyCommand.Path)
$uninstallCopy = [IO.Path]::GetFullPath(
    (Join-Path (Join-Path $localData "MyDM") "uninstaller\uninstall.ps1"))

if ($StopProcesses) {
    Invoke-Step "stop MyDM/MyDMHost processes" {
        foreach ($name in @("MyDM", "MyDMHost")) {
            Get-Process -Name $name -ErrorAction SilentlyContinue |
                Stop-Process -Force -ErrorAction SilentlyContinue
        }
        Start-Sleep -Milliseconds 300
    }
}

# Find only the manifests that point at this installed exe; remove their host
# keys too. Other JSON files in %APPDATA%\MyDM are user data and stay.
$hostNames = @()
if (Test-Path -LiteralPath $configDir -PathType Container) {
    foreach ($file in Get-ChildItem -LiteralPath $configDir -Filter "*.json" -File `
            -ErrorAction SilentlyContinue) {
        try {
            $data = Get-Content -LiteralPath $file.FullName -Raw -Encoding UTF8 |
                ConvertFrom-Json
            if ($data.type -eq "stdio" -and $data.path -and
                    [IO.Path]::GetFullPath([string]$data.path) -ieq $exe) {
                $hostNames += [string]$data.name
            }
        } catch { }
    }
}
foreach ($hostName in $hostNames) {
    if (-not $hostName) { continue }
    $manifestPath = Join-Path $configDir "$hostName.json"
    Invoke-Step "remove native messaging manifest $manifestPath" {
        if (Test-Path -LiteralPath $manifestPath) { Remove-Item -LiteralPath $manifestPath -Force }
    }
    foreach ($base in @(
            "Software\Google\Chrome\NativeMessagingHosts",
            "Software\Microsoft\Edge\NativeMessagingHosts",
            "Software\Mozilla\NativeMessagingHosts")) {
        $keyPath = "HKCU:\$base\$hostName"
        Invoke-Step "remove native host key $keyPath" {
            if (Test-Path -LiteralPath $keyPath) {
                Remove-Item -LiteralPath $keyPath -Recurse -Force
            }
        }
    }
}

$shortcutName = (Get-ItemProperty -LiteralPath $RegistryRoot -Name "ShortcutName" `
    -ErrorAction SilentlyContinue).ShortcutName
if (-not $shortcutName) { $shortcutName = "MyDM" }
$desktopLnk = Join-Path $userProfile "Desktop\$shortcutName.lnk"
$startMenuDir = Join-Path $appData "Microsoft\Windows\Start Menu\Programs\$shortcutName"
Invoke-Step "remove MyDM shortcuts" {
    foreach ($path in @($desktopLnk,
            (Join-Path $startMenuDir "$shortcutName.lnk"),
            (Join-Path $startMenuDir "Uninstall $shortcutName.lnk"))) {
        if (Test-Path -LiteralPath $path) { Remove-Item -LiteralPath $path -Force }
    }
    if (Test-Path -LiteralPath $startMenuDir -PathType Container) {
        $left = Get-ChildItem -LiteralPath $startMenuDir -Force -ErrorAction SilentlyContinue
        if (-not $left) { Remove-Item -LiteralPath $startMenuDir -Force }
    }
}

$runKey = "HKCU:\Software\Microsoft\Windows\CurrentVersion\Run"
Invoke-Step "remove MyDM autostart entry when owned by this install" {
    if (Test-Path -LiteralPath $runKey) {
        $value = (Get-ItemProperty -LiteralPath $runKey -Name "MyDM" `
            -ErrorAction SilentlyContinue).MyDM
        if ($value -and $value.ToString() -like "*$installFull*") {
            Remove-ItemProperty -LiteralPath $runKey -Name "MyDM" -ErrorAction SilentlyContinue
        }
    }
}

Invoke-Step "remove Apps/Uninstall entry $RegistryRoot" {
    if (Test-Path -LiteralPath $RegistryRoot) {
        Remove-Item -LiteralPath $RegistryRoot -Recurse -Force
    }
}

Invoke-Step "delete recorded install folder $installFull" {
    if (Test-Path -LiteralPath $installFull) {
        Remove-Item -LiteralPath $installFull -Recurse -Force
    }
}

if ($Full) {
    Invoke-Step "remove user data (full uninstall)" {
        if (Test-Path -LiteralPath $configDir) {
            Remove-Item -LiteralPath $configDir -Recurse -Force
        }
        foreach ($path in @($nativeDb, "$nativeDb-wal", "$nativeDb-shm")) {
            if (Test-Path -LiteralPath $path) { Remove-Item -LiteralPath $path -Force }
        }
    }
}

# The registered uninstaller lives outside the install tree; delete that copy
# after this process exits (it cannot remove itself while running).
if (-not $WhatIf -and $myPath -ieq $uninstallCopy) {
    $uninstallerDir = Split-Path -Parent $uninstallCopy
    $cleanup = 'ping -n 3 127.0.0.1 >nul & del /f /q "' + $myPath +
               '" & rmdir /q "' + $uninstallerDir + '" 2>nul'
    Start-Process -WindowStyle Hidden -FilePath $env:ComSpec `
        -ArgumentList "/c", $cleanup
}

Write-Host "Uninstalled MyDM from $installFull"
