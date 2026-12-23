#!/usr/bin/env bash
# Start the platform. Local development by default.
set -euo pipefail
cd "$(dirname "$0")"

if [[ ! -d .venv ]]; then
    echo "No virtualenv. Creating one..."
    python3 -m venv .venv
    .venv/bin/pip install -q -r requirements.txt
fi

exec .venv/bin/uvicorn app.main:app --reload --host 127.0.0.1 --port 8000
