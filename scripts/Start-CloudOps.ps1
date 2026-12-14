$ErrorActionPreference = 'Stop'

$root = Split-Path $PSScriptRoot -Parent
$python = Join-Path $root '.venv/Scripts/python.exe'
if (-not (Test-Path -LiteralPath $python -PathType Leaf)) {
    throw "Repository Python is missing: $python. Run scripts/Setup.ps1 first, or use start --create after setup."
}

& $python -X utf8 (Join-Path $PSScriptRoot 'platform.py') start @args
if ($LASTEXITCODE) { throw "CloudOps start failed with exit code $LASTEXITCODE" }
