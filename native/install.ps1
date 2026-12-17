param(
    [string] $InstallDir = "",
    [string] $Version = "1.0.2",
    [string] $ShortcutName = "MyDM",
    [string] $HostName = "",
    [string] $ExtensionId = "",
    [string] $PayloadDir = "",
    [switch] $NoShortcut,
    [switch] $NoStartMenu,
    [switch] $Startup,
    [switch] $StopProcesses,
    [string] $RegistryRoot = "HKCU:\Software\Microsoft\Windows\CurrentVersion\Uninstall\MyDMBetaNative",
    [switch] $WhatIf
)
$ErrorActionPreference = "Stop"

function Invoke-Step {
    param([string] $Description, [scriptblock] $Action)
    if ($WhatIf) { Write-Host "What if: $Description" } else { & $Action }
}

function New-Utf8NoBom {
    param([string] $Path, [string] $Text)
    $dir = Split-Path -Parent $Path
    if ($dir -and -not (Test-Path -LiteralPath $dir)) {
        New-Item -ItemType Directory -Force -Path $dir | Out-Null
    }
    # Chromium rejects a BOM in a native messaging manifest; use it everywhere.
    [IO.File]::WriteAllText($Path, $Text, (New-Object System.Text.UTF8Encoding($false)))
}

function New-Shortcut {
    param([string] $Path, [string] $Target, [string] $WorkDir,
          [string] $Description, [string] $Arguments = "")
    $dir = Split-Path -Parent $Path
    if ($dir -and -not (Test-Path -LiteralPath $dir)) {
        New-Item -ItemType Directory -Force -Path $dir | Out-Null
    }
    $ws = New-Object -ComObject WScript.Shell
    $lnk = $ws.CreateShortcut($Path)
    $lnk.TargetPath = $Target
    if ($Arguments) { $lnk.Arguments = $Arguments }
    $lnk.WorkingDirectory = $WorkDir
    $lnk.Description = $Description
    $lnk.Save()
}

$scriptRoot = Split-Path -Parent $MyInvocation.MyCommand.Path
# All user-data locations follow the environment so tests can isolate them.
$appData = if ($env:APPDATA) { $env:APPDATA } else { Join-Path $env:USERPROFILE "AppData\Roaming" }
$localData = if ($env:LOCALAPPDATA) { $env:LOCALAPPDATA } else { Join-Path $env:USERPROFILE "AppData\Local" }
$userProfile = if ($env:USERPROFILE) { $env:USERPROFILE } else { [Environment]::GetFolderPath("UserProfile") }
if (-not $InstallDir) { $InstallDir = Join-Path $localData "Programs\MyDM Native" }

if (-not $PayloadDir) { $PayloadDir = Join-Path $scriptRoot "payload" }
$installFull = [IO.Path]::GetFullPath($InstallDir)
$payloadFull = [IO.Path]::GetFullPath($PayloadDir)
$driveRoot = [IO.Path]::GetPathRoot($installFull)
if ($installFull -eq $driveRoot -or (Split-Path -Parent $installFull) -eq $installFull) {
    throw "Choose a real installation folder, not a drive root: $installFull"
}
if ($installFull -eq $payloadFull -or $installFull -eq [IO.Path]::GetFullPath($scriptRoot)) {
    throw "Refusing to install into the payload or installer folder: $installFull"
}
$srcExe = Join-Path $payloadFull "MyDM.exe"
$srcUpdater = Join-Path $payloadFull "MyDMDetachedUpdater.exe"
if (-not (Test-Path -LiteralPath $srcExe -PathType Leaf)) {
    throw "Payload has no MyDM.exe: $payloadFull"
}
if (-not (Test-Path -LiteralPath $srcUpdater -PathType Leaf)) {
    throw "Payload has no MyDMDetachedUpdater.exe: $payloadFull"
}

$exe = Join-Path $installFull "MyDM.exe"
$updaterBeside = Join-Path $installFull "MyDMDetachedUpdater.exe"
$updaterDataDir = Join-Path $localData "MyDM\updater"
$updaterData = Join-Path $updaterDataDir "MyDMDetachedUpdater.exe"

if ($StopProcesses) {
    Invoke-Step "stop MyDM/MyDMHost processes" {
        foreach ($name in @("MyDM", "MyDMHost")) {
            Get-Process -Name $name -ErrorAction SilentlyContinue |
                Stop-Process -Force -ErrorAction SilentlyContinue
        }
        Start-Sleep -Milliseconds 300
    }
}

# Mirror the Python installer: back up a real existing install before overwriting.
if (Test-Path -LiteralPath $exe -PathType Leaf) {
    $stamp = Get-Date -Format "yyyyMMdd-HHmmss-ffff"
    $backup = Join-Path $localData "MyDM\backups\installer-$stamp"
    Invoke-Step "back up existing installation to $backup" {
        New-Item -ItemType Directory -Force -Path $backup | Out-Null
        Get-ChildItem -LiteralPath $installFull -Force |
            Copy-Item -Destination $backup -Recurse -Force
    }
}

Invoke-Step "copy payload from $payloadFull to $installFull" {
    New-Item -ItemType Directory -Force -Path $installFull | Out-Null
    Get-ChildItem -LiteralPath $payloadFull -Force |
        Copy-Item -Destination $installFull -Recurse -Force
    Copy-Item -LiteralPath $srcUpdater -Destination $updaterBeside -Force
    New-Item -ItemType Directory -Force -Path $updaterDataDir | Out-Null
    Copy-Item -LiteralPath $srcUpdater -Destination $updaterData -Force
}

$identity = [ordered]@{ product = "MyDM"; version = $Version; channel = "beta" }
$identityJson = $identity | ConvertTo-Json
Invoke-Step "write mydm-install.json in $installFull" {
    New-Utf8NoBom -Path (Join-Path $installFull "mydm-install.json") -Text $identityJson
}

$uninstallPs1 = Join-Path $scriptRoot "uninstall.ps1"
$uninstallerDir = Join-Path $localData "MyDM\uninstaller"
$uninstallCopy = Join-Path $uninstallerDir "uninstall.ps1"
Invoke-Step "install self-contained uninstaller copy at $uninstallCopy" {
    New-Item -ItemType Directory -Force -Path $uninstallerDir | Out-Null
    Copy-Item -LiteralPath $uninstallPs1 -Destination $uninstallCopy -Force
}
# Point at the copy so the Apps entry still works if the repo moves away.
$uninstallCommand = 'powershell.exe -NoProfile -ExecutionPolicy Bypass -File "' +
                    $uninstallCopy + '" -RegistryRoot "' + $RegistryRoot + '"'
Invoke-Step "write Apps/Uninstall entry $RegistryRoot" {
    New-Item -Path $RegistryRoot -Force | Out-Null
    Set-ItemProperty -Path $RegistryRoot -Name "DisplayName" -Value "MyDM Beta (Native)"
    Set-ItemProperty -Path $RegistryRoot -Name "DisplayVersion" -Value $Version
    Set-ItemProperty -Path $RegistryRoot -Name "Publisher" -Value "MyDM"
    Set-ItemProperty -Path $RegistryRoot -Name "InstallLocation" -Value $installFull
    Set-ItemProperty -Path $RegistryRoot -Name "DisplayIcon" -Value $exe
    Set-ItemProperty -Path $RegistryRoot -Name "ShortcutName" -Value $ShortcutName
    Set-ItemProperty -Path $RegistryRoot -Name "UninstallString" -Value $uninstallCommand
    New-ItemProperty -Path $RegistryRoot -Name "NoModify" -Value 1 -PropertyType DWord -Force | Out-Null
}

# Host registration is opt-in; no manifest and no browser keys without -HostName.
if ($HostName) {
    $manifestPath = Join-Path (Join-Path $appData "MyDM") "$HostName.json"
    $origins = @()
    if ($ExtensionId) { $origins = @("chrome-extension://$($ExtensionId.ToLowerInvariant())/") }
    $manifest = [ordered]@{
        name               = $HostName
        description        = "MyDM native messaging host"
        path               = $exe
        type               = "stdio"
        allowed_origins    = $origins
        allowed_extensions = @("mydm@example.com")
    }
    $manifestJson = $manifest | ConvertTo-Json -Depth 5
    Invoke-Step "write native messaging manifest $manifestPath" {
        New-Utf8NoBom -Path $manifestPath -Text $manifestJson
    }
    foreach ($base in @(
            "Software\Google\Chrome\NativeMessagingHosts",
            "Software\Microsoft\Edge\NativeMessagingHosts",
            "Software\Mozilla\NativeMessagingHosts")) {
        $keyPath = "HKCU:\$base\$HostName"
        Invoke-Step "register native host $keyPath" {
            New-Item -Path $keyPath -Force | Out-Null
            Set-ItemProperty -Path $keyPath -Name "(default)" -Value $manifestPath
        }
    }
}

if ($Startup) {
    $runKey = "HKCU:\Software\Microsoft\Windows\CurrentVersion\Run"
    $runValue = '"' + $exe + '"'
    Invoke-Step "add MyDM to HKCU Run" {
        New-Item -Path $runKey -Force | Out-Null
        Set-ItemProperty -Path $runKey -Name "MyDM" -Value $runValue
    }
}

if (-not $NoShortcut) {
    $desktop = Join-Path $userProfile "Desktop"
    Invoke-Step "create desktop shortcut $desktop\$ShortcutName.lnk" {
        New-Shortcut -Path (Join-Path $desktop "$ShortcutName.lnk") -Target $exe `
            -WorkDir $installFull -Description "MyDM $Version Beta"
    }
}
if (-not $NoStartMenu) {
    $startMenu = Join-Path $appData "Microsoft\Windows\Start Menu\Programs\$ShortcutName"
    Invoke-Step "create Start Menu shortcuts in $startMenu" {
        New-Shortcut -Path (Join-Path $startMenu "$ShortcutName.lnk") -Target $exe `
            -WorkDir $installFull -Description "MyDM $Version Beta"
        New-Shortcut -Path (Join-Path $startMenu "Uninstall $ShortcutName.lnk") `
            -Target "powershell.exe" -WorkDir $scriptRoot `
            -Description "Uninstall MyDM Beta" -Arguments $uninstallCommand
    }
}

Write-Host "Installed MyDM $Version to $installFull"
