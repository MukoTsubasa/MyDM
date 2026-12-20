# Chooses the next installer patch version from the release directory.
#
# The release folder is the ordered history of installers, so a build must
# never reuse a version that is already there. This helper is kept separate
# from build_setup.ps1 so it can be tested without running a build.
function Get-NextReleaseVersion {
    param(
        [string] $Directory,
        [string] $Fallback = "1.0.2"
    )
    $highest = $null
    if ($Directory -and (Test-Path -LiteralPath $Directory)) {
        foreach ($file in Get-ChildItem -LiteralPath $Directory -File `
                -Filter 'MyDMNative-Setup-*.exe' -ErrorAction SilentlyContinue) {
            if ($file.Name -match '^MyDMNative-Setup-(\d{1,9})\.(\d{1,9})\.(\d{1,9})\.exe$') {
                $candidate = [version]("{0}.{1}.{2}" -f `
                    $matches[1], $matches[2], $matches[3])
                if (-not $highest -or $candidate -gt $highest) {
                    $highest = $candidate
                }
            }
        }
    }
    if (-not $highest) { return $Fallback }
    return "{0}.{1}.{2}" -f $highest.Major, $highest.Minor, ($highest.Build + 1)
}
