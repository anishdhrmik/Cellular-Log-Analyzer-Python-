#!/usr/bin/env bash
# ----- Deep-Sleep / OTA Summary Generator launcher (macOS / Linux) -----
set -e
cd "$(dirname "$0")"

PY="${PYTHON:-python3}"

if ! "$PY" -m pip show flask >/dev/null 2>&1; then
  echo "Installing Flask..."
  "$PY" -m pip install -r requirements.txt
fi

echo
echo "Starting Deep-Sleep / OTA Summary Generator"
echo "Open  http://127.0.0.1:5000  in your browser."
echo "Press Ctrl+C to stop."
echo
exec "$PY" app.py
