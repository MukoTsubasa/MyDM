param(
    [string] $Exe = "$PSScriptRoot\out\MyDMNative.exe",
    [string] $UpdaterExe = "",
    [string] $OutputDir = "",
    # Omit to take the next patch after the newest MyDMNative-Setup-*.exe in
    # OutputDir, so the release folder stays one ordered history.
    [string] $Version = "",
    [string] $Compiler = "zig",
    # Builds clearly named, asInvoker test wizards that refuse to run without
    # an isolated MYDM_SETUP_TEST_ID namespace. Never ship these.
    [switch] $TestBuild
)
$ErrorActionPreference = "Stop"
$root = $PSScriptRoot
$Exe = (Resolve-Path -LiteralPath $Exe).Path
if (-not $UpdaterExe) { $UpdaterExe = Join-Path (Split-Path $Exe) 'MyDMDetachedUpdater.exe' }
$UpdaterExe = (Resolve-Path -LiteralPath $UpdaterExe).Path
if (-not $OutputDir) {
    $OutputDir = Join-Path $root $(if ($TestBuild) { 'out\test' } else { 'out\release' })
}
$OutputDir = [IO.Path]::GetFullPath($OutputDir)
if (-not $Version) {
    . (Join-Path $root 'release_version.ps1')
    $Version = Get-NextReleaseVersion -Directory $OutputDir
}
if ($Version -notmatch '^\d{1,9}\.\d{1,9}\.\d{1,9}$') {
    throw "Invalid version '$Version'. Expected MAJOR.MINOR.PATCH."
}
$work = Join-Path $OutputDir ("build-" + [guid]::NewGuid().ToString("N"))
New-Item -ItemType Directory -Force -Path $work | Out-Null
$flags = @('-target','x86_64-windows-gnu','-O2','-std=c++20','-DNDEBUG')
if ($TestBuild) { $flags += '-DMYDM_SETUP_TEST_BUILD' }
$manifest = (Join-Path $root $(if ($TestBuild) { 'setup_test.manifest' } else { 'setup.manifest' })).Replace('\','/')
function Link-Wizard([string]$Name, [string]$Zip) {
    $rc = Join-Path $work 'setup.rc'
    $res = Join-Path $work 'setup.res'
    $contents = "#include `"setup_dialog.rc`"`r`n1 RT_MANIFEST `"$manifest`"`r`nSTRINGTABLE`r`nBEGIN`r`n  300 `"$Version`"`r`nEND`r`n"
    if ($Zip) { $contents += "200 RCDATA `"$($Zip.Replace('\','/'))`"`r`n" }
    [IO.File]::WriteAllText($rc,$contents)
    & $Compiler rc /I "$root" $rc $res
    if ($LASTEXITCODE) { throw "Resource compilation failed for $Name" }
    & $Compiler c++ "$work\setup.o" $res @flags -municode "-Wl,--subsystem,windows" `
        -lcomctl32 -lshell32 -lole32 -luuid -ladvapi32 -luser32 -lgdi32 -lversion -o $Name
    if ($LASTEXITCODE) { throw "Link failed for $Name" }
}
Push-Location $root
try {
    & $Compiler c++ 'host_launcher.cpp' @flags -municode -o "$work\MyDMHost.exe"
    if ($LASTEXITCODE) { throw "Host compilation failed" }
    & $Compiler c++ -c 'setup_main.cpp' @flags -o "$work\setup.o"
    if ($LASTEXITCODE) { throw "Setup compilation failed" }
    Link-Wizard "$work\MyDMUninstall.exe" ""
    & "$root\release.ps1" -Exe $Exe -UpdaterExe $UpdaterExe -OutputDir $OutputDir `
        -Version $Version -HelperDir $work
    $base = if ($TestBuild) { "MyDMNative-TestSetup" } else { "MyDMNative-Setup" }
    $setup = Join-Path $OutputDir "$base-$Version.exe"
    Link-Wizard $setup "$OutputDir\MyDMNative-$Version.zip"
    Write-Host "Installer: $setup"
} finally {
    Pop-Location
    Remove-Item -LiteralPath $work -Recurse -Force
}
