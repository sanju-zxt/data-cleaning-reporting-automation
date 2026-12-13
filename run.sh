#!/usr/bin/env bash
# Run the Data Cleaning & Reporting Automation app locally (Linux / macOS).
# Creates .venv if missing, installs requirements, starts uvicorn on 127.0.0.1:8000.
set -euo pipefail
cd "$(dirname "$0")"

if [ ! -x ".venv/bin/python" ]; then
  echo "Creating virtual environment in .venv ..."
  python3 -m venv .venv
fi

.venv/bin/python -m pip install --upgrade pip
.venv/bin/python -m pip install -r requirements.txt

echo "Starting server at http://127.0.0.1:8000/ (Ctrl+C to stop)"
exec .venv/bin/python -m uvicorn app.main:app --host 127.0.0.1 --port 8000
