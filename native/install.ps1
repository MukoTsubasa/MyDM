# Optional command-line entry point. The wizard and CLI share the same
# native install engine, payload validation, backup and ownership checks.
# The production setup and uninstaller are requireAdministrator: run this
# wrapper from an elevated shell for a real install. The asInvoker
# -TestBuild wizard is only for the sentinel-validated test sandbox.
[CmdletBinding(SupportsShouldProcess)]
param(
    [string] $InstallDir = "$env:ProgramFiles\MyDM",
    [string] $Version = "1.0.2",
    [string] $SetupExe = "",
    [string] $PayloadDir = "",
    [ValidateSet("com.mydm.host", "")]
    [string] $HostName = "com.mydm.host",
    [switch] $NoHost,
    [ValidatePattern("^[a-p]{32}$")]
    [string] $ExtensionId,
    [switch] $NoShortcut,
    [switch] $NoStartMenu,
    [switch] $Startup,
    [switch] $Replace,
    [switch] $Launch
)
$ErrorActionPreference = "Stop"
if (-not $SetupExe) {
    $release = if ($PayloadDir) {
        Split-Path -Parent (Split-Path -Parent ([IO.Path]::GetFullPath($PayloadDir)))
    } else { Join-Path $PSScriptRoot "out\release" }
    $SetupExe = Join-Path $release "MyDMNative-Setup-$Version.exe"
}
if ($InstallDir.Contains('"')) { throw 'Invalid installation directory.' }
$target = [IO.Path]::GetFullPath($InstallDir).TrimEnd('\')
$options = @('--install-dir', ('"' + $target + '"'))
if ($NoHost -or -not $HostName) { $options += '--no-host' }
if ($ExtensionId) { $options += @('--extension-id', $ExtensionId.ToLowerInvariant()) }
if ($NoShortcut) { $options += '--no-shortcut' }
if ($NoStartMenu) { $options += '--no-start-menu' }
if ($Startup) { $options += '--startup' }
if ($Replace) { $options += '--replace' }
if (-not $Launch) { $options += '--no-launch' }
if ($PSCmdlet.ShouldProcess($target, "Install native MyDM from $SetupExe")) {
    $p = Start-Process -FilePath $SetupExe -ArgumentList $options -Wait -PassThru
    if ($p.ExitCode) { throw "Native installation failed ($($p.ExitCode))." }
}
