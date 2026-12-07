param(
    [string]$PythonVersion = "auto",
    [string]$Provider = "auto",
    [string]$VenvPath = ".helper-venv",
    [switch]$Recreate
)

$ErrorActionPreference = "Stop"

$repoRoot = Split-Path -Parent $PSScriptRoot
$canonicalScript = Join-Path $repoRoot "addon\bootstrap-helper-env.ps1"

if (-not (Test-Path $canonicalScript)) {
    throw "Canonical bootstrap script not found: $canonicalScript"
}

# A hashtable binds by name. Array splatting would bind these by position.
$arguments = @{
    PythonVersion = $PythonVersion
    Provider = $Provider
    VenvPath = $VenvPath
    Recreate = $Recreate
}

& $canonicalScript @arguments
