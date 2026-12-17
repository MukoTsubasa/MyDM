param(
    [string]$HostExe = "",
    [string]$ExtensionId = "nihibmlkjbinhokgdnchoennmdihbije",
    [switch]$Unregister
)

$hostName = "com.mydm.host"
$configDir = Join-Path $env:APPDATA "MyDM"
$manifest = Join-Path $configDir "$hostName.json"
$roots = @(
    "Software\Google\Chrome\NativeMessagingHosts",
    "Software\Microsoft\Edge\NativeMessagingHosts",
    "Software\Mozilla\NativeMessagingHosts"
)

if ($Unregister) {
    foreach ($root in $roots) {
        $key = "HKCU:\$root\$hostName"
        if (Test-Path $key) { Remove-Item -Path $key -Recurse -Force }
    }
    if (Test-Path $manifest) { Remove-Item -Path $manifest -Force }
    Write-Host "Native host registration removed."
    exit 0
}

if (-not (Test-Path -LiteralPath $HostExe)) {
    throw "Native host executable not found: $HostExe"
}
if ($ExtensionId.Length -ne 32) {
    throw "Extension ID must be 32 characters: $ExtensionId"
}

New-Item -ItemType Directory -Force -Path $configDir | Out-Null
$data = [ordered]@{
    name              = $hostName
    description       = "MyDM native messaging host"
    path              = $HostExe
    type              = "stdio"
    allowed_origins   = @("chrome-extension://$($ExtensionId.ToLower())/")
    allowed_extensions = @("mydm@example.com")
}
$data | ConvertTo-Json -Depth 5 | Set-Content -LiteralPath $manifest -Encoding UTF8

foreach ($root in $roots) {
    $key = "HKCU:\$root\$hostName"
    New-Item -Path $key -Force | Out-Null
    Set-Item -Path $key -Value $manifest
    Write-Host "Registered $key"
}
Write-Host "Manifest: $manifest"
