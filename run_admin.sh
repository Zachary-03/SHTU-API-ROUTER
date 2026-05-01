#!/usr/bin/env bash
set -euo pipefail

cd "$(dirname "$0")"

if [[ -f .env ]]; then
  set -a
  source .env
  set +a
fi

export ADMIN_HOST="${ADMIN_HOST:-127.0.0.1}"
export ADMIN_PORT="${ADMIN_PORT:-10110}"

if [[ -x .venv/bin/python ]]; then
  exec .venv/bin/python -m uvicorn admin_app:app --host "${ADMIN_HOST}" --port "${ADMIN_PORT}"
fi

exec python3 -m uvicorn admin_app:app --host "${ADMIN_HOST}" --port "${ADMIN_PORT}"

