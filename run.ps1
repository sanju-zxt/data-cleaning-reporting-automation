# Run the Data Cleaning & Reporting Automation app locally (Windows / PowerShell).
# Creates .venv if missing, installs requirements, starts uvicorn on 127.0.0.1:8000.
$ErrorActionPreference = "Stop"

$root = Split-Path -Parent $MyInvocation.MyCommand.Path
Push-Location $root
try {
    $venvPy = Join-Path $root ".venv\Scripts\python.exe"
    if (-not (Test-Path $venvPy)) {
        Write-Host "Creating virtual environment in .venv ..."
        $py = Get-Command python -ErrorAction SilentlyContinue
        if (-not $py) { $py = Get-Command py -ErrorAction SilentlyContinue }
        if (-not $py) { throw "Python 3.12 not found on PATH. Install Python 3.12 and re-run." }
        & $py.Source -m venv .venv
    }

    & $venvPy -m pip install --upgrade pip
    & $venvPy -m pip install -r requirements.txt

    Write-Host "Starting server at http://127.0.0.1:8000/ (Ctrl+C to stop)"
    & $venvPy -m uvicorn app.main:app --host 127.0.0.1 --port 8000
}
finally {
    Pop-Location
}
