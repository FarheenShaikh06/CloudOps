$ErrorActionPreference = 'Stop'
$root = Split-Path $PSScriptRoot -Parent
Push-Location $root
try {
    & '.venv/Scripts/python.exe' -u scripts/deploy_monitoring.py
    if ($LASTEXITCODE) { throw 'Monitoring deployment failed' }
    & '.venv/Scripts/python.exe' -u scripts/verify_monitoring.py
    if ($LASTEXITCODE) { throw 'Phase 3 live verification failed' }
    & '.venv/Scripts/python.exe' -u scripts/verify_monitoring_security.py
    if ($LASTEXITCODE) { throw 'Monitoring TLS/RBAC verification failed' }
} finally { Pop-Location }
