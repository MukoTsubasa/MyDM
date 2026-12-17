param(
    [Parameter(Mandatory = $true)]
    [string] $PayloadDir,
    [string] $Version = "1.0.2",
    [string] $OutputDir = "",
    [string] $SevenZip = "",
    [string] $ShortcutName = "MyDMNativeBeta"
)
# Wrap a release payload (see release.ps1) into a single self-extracting
# MyDMNative-Setup-<version>.exe that runs install.ps1 after extraction.
$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $MyInvocation.MyCommand.Path
if (-not $OutputDir) { $OutputDir = Join-Path $root "out" }
$OutputDir = [IO.Path]::GetFullPath($OutputDir)

if (-not $SevenZip) {
    $SevenZip = (Get-Command 7z -ErrorAction SilentlyContinue).Source
    if (-not $SevenZip) { $SevenZip = "C:\Program Files\7-Zip\7z.exe" }
}
if (-not (Test-Path -LiteralPath $SevenZip)) { throw "7-Zip not found: $SevenZip" }
$sfx = Join-Path (Split-Path -Parent $SevenZip) "7zCon.sfx"
if (-not (Test-Path -LiteralPath $sfx)) { throw "7zCon.sfx not found next to $SevenZip" }

$payloadFull = [IO.Path]::GetFullPath($PayloadDir)
if (-not (Test-Path -LiteralPath (Join-Path $payloadFull "MyDM.exe"))) {
    throw "Payload has no MyDM.exe: $payloadFull"
}
if (Get-ChildItem -LiteralPath $payloadFull -Filter "*PrivateHostFixtures*") {
    throw "Refusing to package the private-host test fixture."
}

$work = Join-Path $OutputDir "setup-staging"
if (Test-Path -LiteralPath $work) { Remove-Item -LiteralPath $work -Recurse -Force }
New-Item -ItemType Directory -Force -Path (Join-Path $work "payload") | Out-Null
Copy-Item -LiteralPath (Join-Path $root "install.ps1") -Destination $work
Copy-Item -LiteralPath (Join-Path $root "uninstall.ps1") -Destination $work
Copy-Item -Path (Join-Path $payloadFull "*") -Destination (Join-Path $work "payload") -Recurse -Force

$config = @"
;!@Install@!UTF-8!
Title="MyDM Native Beta $Version"
InstallPath="%%T"
RunProgram="powershell.exe -NoProfile -ExecutionPolicy Bypass -File install.ps1 -PayloadDir payload -ShortcutName $ShortcutName"
;!@InstallEnd@!
"@
# The SFX module expects config.txt at the archive root, without a BOM.
[IO.File]::WriteAllText((Join-Path $work "config.txt"), $config,
    (New-Object System.Text.UTF8Encoding($false)))

New-Item -ItemType Directory -Force -Path $OutputDir | Out-Null
$exe = Join-Path $OutputDir "MyDMNative-Setup-$Version.exe"
if (Test-Path -LiteralPath $exe) { Remove-Item -LiteralPath $exe -Force }
& $SevenZip a -sfx"$sfx" $exe (Join-Path $work "*") | Out-Null
if ($LASTEXITCODE) { throw "7-Zip SFX build failed: $LASTEXITCODE" }
Write-Host "Installer: $exe"
