param(
    [Parameter(Mandatory = $true)]
    [string] $Exe,
    [Parameter(Mandatory = $true)]
    [string] $UpdaterExe,
    [Parameter(Mandatory = $true)]
    [string] $OutputDir,
    [Parameter(Mandatory = $true)]
    [string] $Version
)
$ErrorActionPreference = "Stop"

$scriptRoot = Split-Path -Parent $MyInvocation.MyCommand.Path
$projectRoot = Split-Path -Parent $scriptRoot
$fixture = "MyDMNative-PrivateHostFixtures.exe"
if ((Split-Path -Leaf $Exe) -ieq $fixture -or
        (Split-Path -Leaf $UpdaterExe) -ieq $fixture) {
    throw "Refusing to package $fixture into a release payload."
}
if (-not (Test-Path -LiteralPath $Exe -PathType Leaf)) { throw "Missing exe: $Exe" }
if (-not (Test-Path -LiteralPath $UpdaterExe -PathType Leaf)) {
    throw "Missing updater: $UpdaterExe"
}

$outFull = [IO.Path]::GetFullPath($OutputDir)
New-Item -ItemType Directory -Force -Path $outFull | Out-Null
$stage = Join-Path $outFull "staging\MyDMNative-$Version"
if (Test-Path -LiteralPath $stage) { Remove-Item -LiteralPath $stage -Recurse -Force }
New-Item -ItemType Directory -Force -Path $stage | Out-Null

Copy-Item -LiteralPath $Exe -Destination (Join-Path $stage "MyDM.exe") -Force
Copy-Item -LiteralPath $UpdaterExe -Destination `
    (Join-Path $stage "MyDMDetachedUpdater.exe") -Force
foreach ($name in @("extension", "firefox_extension")) {
    $source = Join-Path $projectRoot $name
    if (-not (Test-Path -LiteralPath $source -PathType Container)) {
        throw "Missing browser extension folder: $source"
    }
    Copy-Item -LiteralPath $source -Destination (Join-Path $stage $name) -Recurse -Force
}

$identity = [ordered]@{ product = "MyDM"; version = $Version; channel = "beta" }
$identityJson = $identity | ConvertTo-Json
[IO.File]::WriteAllText((Join-Path $stage "mydm-install.json"), $identityJson,
    (New-Object System.Text.UTF8Encoding($false)))

$zipPath = Join-Path $outFull "MyDMNative-$Version.zip"
if (Test-Path -LiteralPath $zipPath) { Remove-Item -LiteralPath $zipPath -Force }
$entries = Get-ChildItem -LiteralPath $stage -Force | ForEach-Object { $_.FullName }
Compress-Archive -LiteralPath $entries -DestinationPath $zipPath `
    -CompressionLevel Optimal -Force

# Same fields the native updater verifies (channel/version/sha256/size).
$hash = (Get-FileHash -LiteralPath $zipPath -Algorithm SHA256).Hash.ToLowerInvariant()
$size = (Get-Item -LiteralPath $zipPath).Length
$latest = [ordered]@{ version = $Version; channel = "beta"
    package = "MyDMNative-$Version.zip"; sha256 = $hash; size = $size }
$latestJson = $latest | ConvertTo-Json
[IO.File]::WriteAllText((Join-Path $outFull "latest.json"), $latestJson,
    (New-Object System.Text.UTF8Encoding($false)))

Write-Host "Release $Version staged at $stage"
Write-Host "Package: $zipPath"
Write-Host "Feed:    $(Join-Path $outFull 'latest.json')"
