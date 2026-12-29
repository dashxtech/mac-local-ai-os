#!/bin/zsh
# Start the Mission Control UI (Vite dev server on 127.0.0.1:5173).
set -euo pipefail
cd "$(dirname "$0")/../frontend"
# Install new or updated UI packages automatically (e.g. after an update).
if [[ ! -f node_modules/.package-lock.json || package-lock.json -nt node_modules/.package-lock.json ]]; then
  echo "Installing UI packages…"
  npm install --no-audit --no-fund --loglevel=error
fi
exec npm run dev
