# Local preview with the mock backend. Creates its own venv in TEMP on first run.
$ErrorActionPreference = 'Stop'
$venv = Join-Path $env:TEMP 'colab-h3-venv'
$py = Join-Path $venv 'Scripts\python.exe'
if (-not (Test-Path (Join-Path $venv 'ready'))) {
    py -3.12 -m venv $venv
    & $py -m pip install -q --disable-pip-version-check -r (Join-Path $PSScriptRoot 'requirements.txt')
    if ($LASTEXITCODE -ne 0) { throw 'pip install failed' }
    New-Item -ItemType File (Join-Path $venv 'ready') | Out-Null
}
$env:PYTHONDONTWRITEBYTECODE = '1'
& $py (Join-Path $PSScriptRoot 'src\dev_server.py')
exit $LASTEXITCODE
