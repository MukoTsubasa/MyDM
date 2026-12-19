param(
    [Parameter(Mandatory = $true)]
    [string] $Exe,
    [Parameter(Mandatory = $true)]
    [string] $UpdaterExe,
    [Parameter(Mandatory = $true)]
    [string] $OutputDir,
    [Parameter(Mandatory = $true)]
    [ValidatePattern('^\d{1,9}\.\d{1,9}\.\d{1,9}$')]
    [string] $Version,
    [string] $HelperDir = ""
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
if (-not $HelperDir) { $HelperDir = Split-Path -Parent ([IO.Path]::GetFullPath($Exe)) }
foreach ($file in 'MyDMHost.exe','MyDMUninstall.exe') {
    if (-not (Test-Path -LiteralPath (Join-Path $HelperDir $file) -PathType Leaf)) {
        throw "Missing $file. Run build_setup.ps1 to build the native helpers."
    }
}
New-Item -ItemType Directory -Force -Path $outFull | Out-Null
$stage = Join-Path $outFull "staging\MyDMNative-$Version"
if (Test-Path -LiteralPath $stage) { Remove-Item -LiteralPath $stage -Recurse -Force }
New-Item -ItemType Directory -Force -Path $stage | Out-Null

Copy-Item -LiteralPath $Exe -Destination (Join-Path $stage "MyDM.exe") -Force
Copy-Item -LiteralPath $UpdaterExe -Destination `
    (Join-Path $stage "MyDMUpdater.exe") -Force
foreach ($file in 'MyDMHost.exe','MyDMUninstall.exe') {
    Copy-Item -LiteralPath (Join-Path $HelperDir $file) -Destination $stage
}
$utf8 = New-Object System.Text.UTF8Encoding($false)
$chromiumExtensionId = ''
foreach ($name in @("extension", "firefox_extension")) {
    $source = Join-Path $projectRoot $name
    if (-not (Test-Path -LiteralPath $source -PathType Container)) {
        throw "Missing browser extension folder: $source"
    }
    $dest = Join-Path $stage $name
    New-Item -ItemType Directory -Path $dest | Out-Null
    Get-ChildItem $source -File | Where-Object { $_.Extension -in '.js','.html','.css' } |
        Copy-Item -Destination $dest
    Copy-Item -LiteralPath (Join-Path $source 'icons') -Destination $dest -Recurse
    # Native-only production package. The legacy Python extension source is
    # untouched and keeps its HTTP fallback; only these staged copies are
    # rewritten so a dropped native host can never silently switch to HTTP.
    $worker = Join-Path $dest 'background.js'
    if (Test-Path -LiteralPath $worker) {
        $js = Get-Content -LiteralPath $worker -Raw -Encoding UTF8
        $js = $js.Replace(
            "const NATIVE_PREVIEW = chrome.runtime.getManifest().short_name === 'MyDM Native';",
            "const NATIVE_PREVIEW = true; /* native-only production package */")
        $js = $js.Replace(
            "const NATIVE_PREVIEW = browser.runtime.getManifest().short_name === 'MyDM Native';",
            "const NATIVE_PREVIEW = true; /* native-only production package */")
        $js = $js.Replace(
            "const HOST_NAME = NATIVE_PREVIEW ? 'com.mydm.preview.host' : 'com.mydm.host';",
            "const HOST_NAME = 'com.mydm.host';")
        if (-not $js.Contains("const NATIVE_PREVIEW = true;") -or
                -not $js.Contains("const HOST_NAME = 'com.mydm.host';")) {
            throw "Native-only worker rewrite failed for $worker"
        }
        [IO.File]::WriteAllText($worker, $js, $utf8)
    }
    $manifest = Get-Content -LiteralPath (Join-Path $source 'manifest.json') -Encoding UTF8 -Raw | ConvertFrom-Json
    $manifest.short_name = 'MyDM'
    $manifest.name = 'MyDM Beta Integration'
    if ($name -eq 'extension') {
        # Public key pins the unpacked Chromium preview ID across install paths.
        $manifest | Add-Member -NotePropertyName key -NotePropertyValue 'MIIBIjANBgkqhkiG9w0BAQEFAAOCAQ8AMIIBCgKCAQEAqZpYoH2WrTcynTcKgSVTONdUO42rzCsvuX6sj8OPzrtp279DUNF962YlFEow+I/bhkd+iaQUe9Aw+FBNYZ6IJ/XwmEE/5+3Cs2eL6lzEMUuQniNSP0uuSY5ZVfEXDPclTcfthVyLCqGXTxusToJjtZVcYhjHAKUgOlaZ5ivh0UyzZ/yld7ujNY9CgpXWroicbq3SJsmMfrCUQocJKMUdjls+AEZ1FCQXHqVFDu3aEdYtEWscIpGsGyySGyf4R2dbHOCnaVgqjhWqGBHcGAgtzL+lseUHvk+9k3CBDZb8J8IcWx+Y0z5HsWKSPMv1xqXomI2DRGrem2+zH2LnYgj/vwIDAQAB'
        $digest = [Security.Cryptography.SHA256]::Create().ComputeHash(
            [Convert]::FromBase64String($manifest.key))
        $chars = foreach ($byte in $digest[0..15]) {
            [char](97 + ($byte -shr 4)); [char](97 + ($byte -band 15))
        }
        $chromiumExtensionId = -join $chars
    } else {
        $manifest.applications.gecko.id = 'mydm@example.com'
    }
    [IO.File]::WriteAllText((Join-Path $dest 'manifest.json'), ($manifest | ConvertTo-Json -Depth 12), $utf8)
}

$identity = [ordered]@{ product = "MyDM"; version = $Version; channel = "beta"
    edition = "native-preview"; extension_id = $chromiumExtensionId }
if (-not ("MyDmResourceStamp" -as [type])) {
    Add-Type -TypeDefinition @"
using System;
using System.Runtime.InteropServices;
public static class MyDmResourceStamp {
    [DllImport("kernel32", SetLastError = true, CharSet = CharSet.Unicode)]
    public static extern IntPtr BeginUpdateResource(string file, bool deleteExisting);
    [DllImport("kernel32", SetLastError = true)]
    public static extern bool UpdateResource(IntPtr update, IntPtr type, IntPtr name,
                                             ushort language, byte[] data, uint size);
    [DllImport("kernel32", SetLastError = true)]
    public static extern bool EndUpdateResource(IntPtr update, bool discard);
}
"@
}
$stagedExe = Join-Path $stage "MyDM.exe"
$handle = [MyDmResourceStamp]::BeginUpdateResource($stagedExe, $false)
if ($handle -eq [IntPtr]::Zero) { throw "Cannot open staged MyDM.exe for identity embedding." }
$identityBytes = [Text.Encoding]::UTF8.GetBytes(($identity | ConvertTo-Json -Compress))
$updated = [MyDmResourceStamp]::UpdateResource(
    $handle, [IntPtr]10, [IntPtr]4200, 0, $identityBytes, [uint32]$identityBytes.Length)
$finished = [MyDmResourceStamp]::EndUpdateResource($handle, (-not $updated))
if (-not $updated -or -not $finished) {
    throw "Cannot embed the installation identity into the staged MyDM.exe."
}

$zipPath = Join-Path $outFull "MyDMNative-$Version.zip"
if (Test-Path -LiteralPath $zipPath) { Remove-Item -LiteralPath $zipPath -Force }
Add-Type -AssemblyName System.IO.Compression,System.IO.Compression.FileSystem
$archive = [IO.Compression.ZipFile]::Open($zipPath, [IO.Compression.ZipArchiveMode]::Create)
try {
    foreach ($item in (Get-ChildItem -LiteralPath $stage -File -Recurse)) {
        $relative = $item.FullName.Substring($stage.Length + 1).Replace('\','/')
        [IO.Compression.ZipFileExtensions]::CreateEntryFromFile($archive, $item.FullName, $relative) | Out-Null
    }
} finally { $archive.Dispose() }

# Same fields the native updater verifies (channel/version/sha256/size).
$hash = (Get-FileHash -LiteralPath $zipPath -Algorithm SHA256).Hash.ToLowerInvariant()
$size = (Get-Item -LiteralPath $zipPath).Length
$latest = [ordered]@{ schema = 1; architecture = "x64"; version = $Version; channel = "beta"
    package = "MyDMNative-$Version.zip"; sha256 = $hash; size = $size }
$latestJson = $latest | ConvertTo-Json
[IO.File]::WriteAllText((Join-Path $outFull "latest.json"), $latestJson,
    (New-Object System.Text.UTF8Encoding($false)))

Write-Host "Release $Version staged at $stage"
Write-Host "Package: $zipPath"
Write-Host "Feed:    $(Join-Path $outFull 'latest.json')"
