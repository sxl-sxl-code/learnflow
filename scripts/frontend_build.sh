#!/usr/bin/env bash
set -euo pipefail

project_root=$(cd "$(dirname "$0")/.." && pwd)
node_bin="${NODE_BIN:-$project_root/.tools/bin/node}"

if [[ ! -x "$node_bin" ]]; then
  node_bin=$(command -v node || true)
fi
if [[ -z "$node_bin" || ! -x "$node_bin" ]]; then
  echo "Node.js >= 20.9 is required." >&2
  exit 1
fi

cd "$project_root/frontend"
exec "$node_bin" node_modules/next/dist/bin/next build --webpack
