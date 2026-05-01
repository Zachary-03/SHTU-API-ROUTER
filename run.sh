#!/usr/bin/env bash
set -euo pipefail

cd "$(dirname "$0")"

if [[ -f .env ]]; then
  set -a
  source .env
  set +a
fi

if [[ -x .venv/bin/python ]]; then
  exec .venv/bin/python -m uvicorn app:app --host "${PROXY_HOST:-0.0.0.0}" --port "${PROXY_PORT:-8000}"
fi

exec python3 -m uvicorn app:app --host "${PROXY_HOST:-0.0.0.0}" --port "${PROXY_PORT:-8000}"
