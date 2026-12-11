#!/usr/bin/env bash
set -euo pipefail
ROOT="$(cd "$(dirname "$0")" && pwd)"
cd "$ROOT"
if [[ -f .venv/bin/activate ]]; then
  # shellcheck disable=SC1091
  source .venv/bin/activate
fi
export PYTHONPATH="$ROOT/src:${PYTHONPATH:-}"
HOST="${HOST:-0.0.0.0}"
PORT="${PORT:-8765}"
exec python "$ROOT/scripts/start_web.py" --host "$HOST" --port "$PORT"
