# Build memclean.fpk
#
#   pwsh -File build.ps1                 unsigned local package (memclean.fpk)
#   pwsh -File build.ps1 -Sign           sign with the imported developer certificate
#   pwsh -File build.ps1 -Fnpack C:\path\to\fnpack.exe
#
# Requires the official fnpack tool (defaults to tools\fnpack.exe).
# NOTE: keep this file ASCII-only. Windows PowerShell 5.1 reads BOM-less
# scripts as ANSI, so non-ASCII text here would break on some machines.

[CmdletBinding()]
param(
    [string]$Fnpack = "",
    [switch]$Sign,
    [switch]$Clean
)

$ErrorActionPreference = "Stop"
$root = if ($PSScriptRoot) { $PSScriptRoot } else { Split-Path -Parent $MyInvocation.MyCommand.Path }
$project = Join-Path $root "memclean"
$output = Join-Path $root "memclean.fpk"

if (-not (Test-Path $project)) {
    throw "Project directory not found: $project"
}

if (-not $Fnpack) {
    $local = Join-Path $root "tools\fnpack.exe"
    if (Test-Path $local) {
        $Fnpack = $local
    }
    elseif (Get-Command fnpack -ErrorAction SilentlyContinue) {
        $Fnpack = "fnpack"
    }
    else {
        throw "fnpack not found. Put it at tools\fnpack.exe or pass -Fnpack <path>. Download: https://developer.fnnas.com/docs/cli/fnpack/"
    }
}

# Drop Python byte-code caches so they never end up inside the package.
Get-ChildItem -Path $project -Recurse -Directory -Filter "__pycache__" -ErrorAction SilentlyContinue |
    ForEach-Object { Remove-Item -Recurse -Force $_.FullName }

if ($Clean -and (Test-Path $output)) {
    Remove-Item -Force $output
}

Push-Location $root
try {
    if ($Sign) {
        Write-Host "Building signed package with the developer certificate ..."
        & $Fnpack build --directory $project
    }
    else {
        Write-Host "Building unsigned package (local/testing only) ..."
        & $Fnpack build --nosign --directory $project
    }

    if ($LASTEXITCODE -ne 0) {
        throw "fnpack failed with exit code $LASTEXITCODE"
    }
}
finally {
    Pop-Location
}

if (Test-Path $output) {
    $info = Get-Item $output
    Write-Host ""
    Write-Host "OK: $($info.FullName)"
    Write-Host ("Size: {0:N0} bytes" -f $info.Length)
}
else {
    throw "Package not found: $output"
}
