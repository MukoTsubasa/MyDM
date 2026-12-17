param([switch]$RemoveSettings)

$ErrorActionPreference = "Stop"
$key = "HKLM:\Software\Microsoft\Windows\CurrentVersion\Uninstall\MyDMBeta"
if (-not (Test-Path $key)) {
    throw "No registered MyDM installation found. Use the installed MyDM uninstaller."
}
$entry = Get-ItemProperty -Path $key
$helper = $entry.UninstallString.Trim('"')
if (-not (Test-Path -LiteralPath $helper)) {
    throw "MyDM uninstaller not found: $helper"
}
if ($RemoveSettings) {
    Start-Process -FilePath $helper -ArgumentList "--full", "--yes" -Wait
} else {
    Start-Process -FilePath $helper -Wait
}
