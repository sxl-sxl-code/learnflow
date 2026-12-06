#!/usr/bin/env bash
set -euo pipefail

export DATABASE_URL="${DATABASE_URL:-sqlite+pysqlite:////tmp/learnflow-http-smoke-$$.db}"
export REDIS_URL="${REDIS_URL:-redis://localhost:6399/0}"
export RATE_LIMIT_ENABLED="${RATE_LIMIT_ENABLED:-false}"
export PYTHONPATH="${PYTHONPATH:-backend}"

uvicorn app.main:app --host 127.0.0.1 --port 8012 >/tmp/learnflow-uvicorn.log 2>&1 &
api_pid=$!
trap 'kill "$api_pid" 2>/dev/null || true; wait "$api_pid" 2>/dev/null || true' EXIT

for _ in {1..40}; do
  if curl --fail --silent http://127.0.0.1:8012/ >/dev/null; then
    break
  fi
  sleep 0.25
done

curl --fail --silent http://127.0.0.1:8012/ >/dev/null
LEARNFLOW_URL=http://127.0.0.1:8012/api/v1 python scripts/e2e_demo.py
