$ErrorActionPreference = 'Stop'
python (Join-Path $PSScriptRoot 'manage.py') setup
if ($LASTEXITCODE) { throw 'Local dependency setup failed' }
python (Join-Path $PSScriptRoot 'manage.py') install-tools
if ($LASTEXITCODE) { throw 'kind tool installation failed' }
