$ErrorActionPreference = 'Stop'
python (Join-Path $PSScriptRoot 'manage.py') cleanup
if ($LASTEXITCODE) { throw 'Scoped cluster cleanup failed' }
