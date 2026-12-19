# Native-only uninstall wrapper.
# It never launches the legacy Python uninstaller through a shared path:
# the native Apps registration, the registered UninstallString, matching
# local/external helper hashes and the installed MyDM.exe embedded native
# identity are all required before the helper is started.
[CmdletBinding(SupportsShouldProcess)]
param([switch] $Full)
$ErrorActionPreference = "Stop"
$key = 'HKLM:\Software\Microsoft\Windows\CurrentVersion\Uninstall\MyDMBeta'
$entry = Get-ItemProperty -LiteralPath $key -ErrorAction Stop
$install = $entry.InstallLocation
if (-not $install) { throw "No native MyDM registration was found. Use Settings > Apps." }
$local = Join-Path $install 'MyDMUninstall.exe'
$external = Join-Path $env:LOCALAPPDATA 'MyDM\uninstaller\MyDMUninstall.exe'
$expected = '"' + $external + '"'
if ($entry.UninstallString -ne $expected) {
    throw "The registered uninstall command does not match the native helper."
}
foreach ($file in $local, $external) {
    if (-not (Test-Path -LiteralPath $file -PathType Leaf)) {
        throw "Native uninstall helper not found: $file"
    }
    if ((Get-Item -LiteralPath $file).Attributes -band [IO.FileAttributes]::ReparsePoint) {
        throw "Refusing a linked uninstall helper: $file"
    }
}
if ((Get-FileHash -LiteralPath $local).Hash -ne (Get-FileHash -LiteralPath $external).Hash) {
    throw "The external uninstall helper does not match the installed copy."
}
$appExe = Join-Path $install 'MyDM.exe'
if (-not (Test-Path -LiteralPath $appExe -PathType Leaf)) {
    throw "Installed MyDM.exe not found: $appExe"
}
if (-not ("MyDmIdentityProbe" -as [type])) {
    Add-Type -TypeDefinition @"
using System;
using System.Runtime.InteropServices;
public static class MyDmIdentityProbe {
    [DllImport("kernel32", SetLastError = true, CharSet = CharSet.Unicode)]
    public static extern IntPtr LoadLibraryEx(string file, IntPtr reserved, uint flags);
    [DllImport("kernel32", SetLastError = true)]
    public static extern IntPtr FindResource(IntPtr module, IntPtr name, IntPtr type);
    [DllImport("kernel32", SetLastError = true)]
    public static extern IntPtr LoadResource(IntPtr module, IntPtr resource);
    [DllImport("kernel32", SetLastError = true)]
    public static extern IntPtr LockResource(IntPtr resource);
    [DllImport("kernel32", SetLastError = true)]
    public static extern uint SizeofResource(IntPtr module, IntPtr resource);
    [DllImport("kernel32")]
    public static extern bool FreeLibrary(IntPtr module);
}
"@
}
$module = [MyDmIdentityProbe]::LoadLibraryEx($appExe, [IntPtr]::Zero, 0x22)
if ($module -eq [IntPtr]::Zero) { throw "Cannot read the installed MyDM identity." }
try {
    $resource = [MyDmIdentityProbe]::FindResource($module, [IntPtr]4200, [IntPtr]10)
    if ($resource -eq [IntPtr]::Zero) { throw "The installed MyDM has no embedded identity." }
    $pointer = [MyDmIdentityProbe]::LockResource(
        [MyDmIdentityProbe]::LoadResource($module, $resource))
    $size = [MyDmIdentityProbe]::SizeofResource($module, $resource)
    if ($pointer -eq [IntPtr]::Zero -or $size -eq 0 -or $size -gt 8192) {
        throw "The installed MyDM identity is malformed."
    }
    $bytes = New-Object byte[] $size
    [Runtime.InteropServices.Marshal]::Copy($pointer, $bytes, 0, $size)
    $identity = [Text.Encoding]::UTF8.GetString($bytes) | ConvertFrom-Json
} finally {
    [MyDmIdentityProbe]::FreeLibrary($module) | Out-Null
}
if ($identity.product -ne 'MyDM' -or $identity.edition -ne 'native-preview' -or
        $identity.channel -ne 'beta') {
    throw "The installed MyDM identity is not a native MyDM Beta record."
}
$options = @('--yes')
if ($Full) { $options += '--full' }
if ($PSCmdlet.ShouldProcess($external, 'Uninstall MyDM Beta (native identity required)')) {
    $p = Start-Process -FilePath $external -ArgumentList $options -Wait -PassThru
    if ($p.ExitCode) { throw "Native uninstall failed ($($p.ExitCode))." }
}