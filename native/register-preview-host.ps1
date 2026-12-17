param(
    [string] $ExtensionId,
    [switch] $Unregister,
    [switch] $ManifestOnly
)
$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $MyInvocation.MyCommand.Path
$hostName = "com.mydm.preview.host"
$configDir = Join-Path $env:APPDATA "MyDM"
$manifestPath = Join-Path $configDir "$hostName.json"
$hostExe = Join-Path $root "out\MyDMNative.exe"
$keys = @(
    "Software\Google\Chrome\NativeMessagingHosts",
    "Software\Microsoft\Edge\NativeMessagingHosts",
    "Software\Mozilla\NativeMessagingHosts"
)

if ($Unregister) {
    foreach ($base in $keys) {
        $path = "HKCU:\$base\$hostName"
        if (Test-Path $path) { Remove-Item $path -Recurse -Force }
    }
    if (Test-Path $manifestPath) { Remove-Item $manifestPath -Force }
    Write-Host "Removed the opt-in native preview host."
    exit 0
}

if (-not $ExtensionId) {
    throw "Pass -ExtensionId <32-character Chromium extension id>."
}
if ($ExtensionId -notmatch '^[a-p]{32}$') {
    throw "Extension IDs are 32 characters using a-p only."
}
if (-not (Test-Path $hostExe)) {
    throw "Build the preview first: powershell -File native\build.ps1"
}

New-Item -ItemType Directory -Force -Path $configDir | Out-Null
$manifest = [ordered]@{
    name = $hostName
    description = "MyDM native preview host (opt-in; separate from the installed app)"
    path = (Resolve-Path $hostExe).Path
    type = "stdio"
    allowed_origins = @("chrome-extension://$($ExtensionId.ToLower())/")
    allowed_extensions = @("mydm@example.com")
}
# Write UTF-8 without a BOM; Chromium rejects a leading BOM in the manifest.
$json = $manifest | ConvertTo-Json
[IO.File]::WriteAllText($manifestPath, $json,
    (New-Object System.Text.UTF8Encoding($false)))

if ($ManifestOnly) {
    Write-Host "Manifest written without registry changes."
    exit 0
}
foreach ($base in $keys) {
    $path = "HKCU:\$base\$hostName"
    New-Item -Path $path -Force | Out-Null
    Set-ItemProperty -Path $path -Name "(default)" -Value $manifestPath
    Write-Host "Registered: $base\$hostName"
}
Write-Host ""
Write-Host "Manifest: $manifestPath"
Write-Host "This host is separate from com.mydm.host; the installed extension"
Write-Host "still uses the Python engine unless you point a test profile at"
Write-Host "$hostName explicitly."
