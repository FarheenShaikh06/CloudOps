$ErrorActionPreference = 'Stop'
$root = Split-Path $PSScriptRoot -Parent
foreach ($command in @('create', 'build', 'deploy')) {
    python (Join-Path $PSScriptRoot 'manage.py') $command
    if ($LASTEXITCODE) { throw "Deployment step failed: $command" }
}
& (Join-Path $root '.venv/Scripts/python.exe') (Join-Path $PSScriptRoot 'manage.py') verify
if ($LASTEXITCODE) { throw 'Phase 2 live verification failed' }
