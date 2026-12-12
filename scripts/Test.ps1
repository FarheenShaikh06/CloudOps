$ErrorActionPreference = 'Stop'
$root = Split-Path $PSScriptRoot -Parent
Push-Location $root
try {
    & '.venv/Scripts/python.exe' -m pytest -q
    if ($LASTEXITCODE) { throw 'Tests failed' }
} finally { Pop-Location }
