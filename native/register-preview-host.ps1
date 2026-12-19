param(
    [string] $ExtensionId = "iomlkcbnpnamjpadiibpdkkkbfokcell",
    [string] $HostExe = "$PSScriptRoot\out\release\staging\MyDMNative-1.0.2\MyDMHost.exe",
    [switch] $Unregister,
    [switch] $ManifestOnly
)
$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $MyInvocation.MyCommand.Path
$hostName = "com.mydm.preview.host"
$configDir = Join-Path $env:APPDATA "MyDM"
$manifestPath = Join-Path $configDir "$hostName.json"
$keys = @(
    "Software\Google\Chrome\NativeMessagingHosts",
    "Software\Microsoft\Edge\NativeMessagingHosts",
    "Software\Mozilla\NativeMessagingHosts"
)

if ($Unregister) {
    foreach ($base in $keys) {
        $path = "HKCU:\$base\$hostName"
        if ((Test-Path $path) -and (Get-Item $path).GetValue('') -eq $manifestPath) {
            Remove-Item -LiteralPath $path -Force
        }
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
if ((Split-Path -Leaf $HostExe) -ne 'MyDMHost.exe' -or
        -not (Test-Path -LiteralPath $HostExe -PathType Leaf) -or
        -not (Test-Path -LiteralPath (Join-Path (Split-Path $HostExe) 'MyDM.exe') -PathType Leaf)) {
    throw "Build the preview and run native\build_setup.ps1 first."
}
foreach ($base in $keys) {
    $path = "HKCU:\$base\$hostName"
    if (-not $ManifestOnly -and (Test-Path $path) -and (Get-Item $path).GetValue('') -ne $manifestPath) {
        throw "Another native preview already owns $path"
    }
}

New-Item -ItemType Directory -Force -Path $configDir | Out-Null
$manifest = [ordered]@{
    name = $hostName
    description = "MyDM native preview host (opt-in; separate from the installed app)"
    path = (Resolve-Path $hostExe).Path
    type = "stdio"
    allowed_origins = @("chrome-extension://$($ExtensionId.ToLower())/")
    allowed_extensions = @("mydm-preview@example.com")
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
