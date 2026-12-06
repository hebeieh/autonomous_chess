#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
HOST="${HOST:-127.0.0.1}"
PORT="${1:-8080}"

echo "============================================================"
echo " Autonomous Chess Board — Offline Presentation Server"
echo " URL: http://${HOST}:${PORT}/index.html"
echo " Speaker notes: press 'S' in browser (localhost avoids file:// iframe block)"
echo " Fullscreen: press 'F' | Overview: press 'O' | Stop: Ctrl+C"
echo "============================================================"

exec python3 -m http.server "${PORT}" --bind "${HOST}" --directory "${SCRIPT_DIR}"
