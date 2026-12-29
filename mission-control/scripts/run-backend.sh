#!/bin/zsh
# Start the Mac Local AI OS backend from this folder.
# Always on http://127.0.0.1:8090 (this Mac). When LAN access is enabled
# on the Security page, also on https://<this-mac>.local:<port> (same process).
# The background service (Settings > Startup) runs this same script.
set -euo pipefail
cd "$(dirname "$0")/../backend"
if [[ ! -x .venv/bin/python ]]; then
  echo "Python environment missing. Run scripts/install.sh first." >&2
  exit 1
fi
if lsof -nP -iTCP:8090 -sTCP:LISTEN >/dev/null 2>&1; then
  if [[ "${LOCAL_AI_SERVICE:-}" == "1" ]]; then
    # background service: wait until the copy started in Terminal stops, then take over
    echo "Port 8090 is in use (app open in Terminal?). Waiting for it to stop…"
    while lsof -nP -iTCP:8090 -sTCP:LISTEN >/dev/null 2>&1; do sleep 5; done
  else
    echo "Port 8090 is already in use. Stop the old backend first (Ctrl+C in its terminal)," >&2
    echo "or, if it runs in the background, use Settings > Startup in the app." >&2
    exit 1
  fi
fi
# The backend also serves the built UI: rebuild it when it is missing or older than the source.
if command -v npm >/dev/null 2>&1 && [[ -f ../frontend/package.json ]]; then
  fe=../frontend
  if [[ ! -f $fe/node_modules/.package-lock.json || $fe/package-lock.json -nt $fe/node_modules/.package-lock.json ]]; then
    echo "Installing UI packages…"
    (cd $fe && npm install --no-audit --no-fund --loglevel=error >/dev/null) || echo "Installing UI packages failed." >&2
  fi
  if [[ -d $fe/node_modules ]] && { [[ ! -f $fe/dist/index.html ]] || \
     [[ -n "$(find $fe/src $fe/public $fe/index.html $fe/package-lock.json -newer $fe/dist/index.html -print -quit 2>/dev/null)" ]]; }; then
    echo "Building the UI (frontend/dist)…"
    (cd $fe && npm run build >/dev/null) || echo "UI build failed; the previous build is served." >&2
  fi
fi
exec .venv/bin/python -m app.serve
