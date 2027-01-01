#!/usr/bin/env bash
# Startet das Verspätungs-Browsertool auf http://localhost:8000
set -euo pipefail
cd "$(dirname "$0")"
PORT="${PORT:-8000}"
echo "Starte auf http://0.0.0.0:${PORT} …"
exec python3 -m uvicorn app:app --host 0.0.0.0 --port "${PORT}"
