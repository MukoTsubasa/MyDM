param(
    [string] $Compiler = "zig",
    [string] $OutputPath = "",
    [switch] $PrivateHostFixtures
)
$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $MyInvocation.MyCommand.Path
$out = Join-Path $root "out"
$fixtureFlags = @()
if ($PrivateHostFixtures) {
    if (-not $OutputPath -or (Split-Path -Leaf $OutputPath) -ne "MyDMNative-PrivateHostFixtures.exe") {
        throw "Fixture builds require a separate MyDMNative-PrivateHostFixtures.exe output path."
    }
    $out = Split-Path -Parent ([IO.Path]::GetFullPath($OutputPath))
    $fixtureFlags = @("-DMYDM_PRIVATE_HOST_FIXTURES")
}
if (-not (Get-Command $Compiler -ErrorAction SilentlyContinue)) {
    $packages = Join-Path $env:LOCALAPPDATA "Microsoft\WinGet\Packages"
    $installed = $null
    foreach ($package in (Get-ChildItem $packages -Directory -Filter "zig.zig*" `
            -ErrorAction SilentlyContinue)) {
        $installed = Get-ChildItem $package.FullName -Recurse -File `
            -Filter "zig.exe" -ErrorAction SilentlyContinue | Select-Object -First 1
        if ($installed) { break }
    }
    if (-not $installed) { throw "Install Zig or provide -Compiler <path-to-zig.exe>" }
    $Compiler = $installed.FullName
}
New-Item -ItemType Directory -Force -Path $out | Out-Null
$exe = if ($OutputPath) { $OutputPath } else { Join-Path $out "MyDMNative.exe" }
$resource = Join-Path $out "app.res"
Push-Location $root
try {
    & $Compiler rc "app.rc" $resource
    if ($LASTEXITCODE -ne 0) { throw "Resource build failed: $LASTEXITCODE" }
} finally {
    Pop-Location
}
& $Compiler c++ (Join-Path $root "main.cpp") $resource -target x86_64-windows-gnu `
    -std=c++20 -O2 -DNDEBUG @fixtureFlags `
    -municode "-Wl,--subsystem,windows" `
    -lcomctl32 -lcomdlg32 -lwinhttp -lshell32 -lole32 -lgdi32 -lgdiplus -lws2_32 -lbcrypt -ldwmapi -luxtheme -lsecur32 -lcrypt32 -lwintrust -lwinmm -ladvapi32 -o $exe
if ($LASTEXITCODE -ne 0) { throw "Native build failed: $LASTEXITCODE" }
# Detached updater (updater_service.h / detached_updater_main.cpp): exact
# verified command from zip_extract.h docs, placed beside the output exe.
if ($PrivateHostFixtures) {
    Write-Output "Built private-host test fixture $exe"
    return
}
$detachedExe = Join-Path (Split-Path -Parent $exe) "MyDMDetachedUpdater.exe"
& $Compiler c++ (Join-Path $root "detached_updater_main.cpp") -target x86_64-windows-gnu `
    -std=c++17 -O2 -I $root -municode -lbcrypt -o $detachedExe
if ($LASTEXITCODE -ne 0) { throw "Detached updater build failed: $LASTEXITCODE" }
$smoke = Join-Path $out ("smoke-" + [Guid]::NewGuid().ToString("N") + ".sqlite3")
try {
    $process = Start-Process -FilePath $exe -ArgumentList @("--self-test", ('"' + $smoke + '"')) `
        -Wait -PassThru
    if ($process.ExitCode -ne 0) { throw "Native persistence smoke test failed: $($process.ExitCode)" }
} finally {
    Remove-Item -LiteralPath $smoke, "$smoke-wal", "$smoke-shm" -ErrorAction SilentlyContinue
}
Write-Output "Built $exe (persistence smoke test passed)"
