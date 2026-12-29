#!/usr/bin/env bash
set -euo pipefail

project_root=$(cd "$(dirname "$0")/.." && pwd)
node_bin="${NODE_BIN:-$project_root/.tools/bin/node}"
api_log=/tmp/learnflow-integration-api.log
web_log=/tmp/learnflow-integration-web.log

if [[ ! -x "$node_bin" ]]; then
  node_bin=$(command -v node || true)
fi
if [[ -z "$node_bin" || ! -x "$node_bin" ]]; then
  echo "Linux Node.js is required; activate conda environment learnflow." >&2
  exit 1
fi

cd "$project_root"
PYTHONPATH=backend uvicorn app.main:app --host 127.0.0.1 --port 8010 >"$api_log" 2>&1 &
api_pid=$!
"$node_bin" frontend/node_modules/next/dist/bin/next start frontend --hostname 127.0.0.1 --port 3000 >"$web_log" 2>&1 &
web_pid=$!
trap 'kill "$api_pid" "$web_pid" 2>/dev/null || true; wait "$api_pid" "$web_pid" 2>/dev/null || true' EXIT

for _ in {1..80}; do
  if curl --fail --silent http://127.0.0.1:8010/api/v1/health >/dev/null && curl --fail --silent http://127.0.0.1:3000 >/dev/null; then
    break
  fi
  sleep 0.25
done

health=$(curl --fail --silent http://127.0.0.1:8010/api/v1/health)
cors=$(curl --silent --include --request OPTIONS \
  --header 'Origin: http://localhost:3000' \
  --header 'Access-Control-Request-Method: POST' \
  http://127.0.0.1:8010/api/v1/research/library)
echo "$cors" | grep --ignore-case --quiet 'access-control-allow-origin: http://localhost:3000'

for route in / /search /reader /library /ideas /review /chat /settings; do
  curl --fail --silent "http://127.0.0.1:3000$route" | grep --quiet 'LearnFlow'
done

echo "API health: $health"
echo "CORS origin: ok"
echo "Frontend routes: / /search /reader /library /ideas /review /chat /settings ok"
