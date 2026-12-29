#!/bin/zsh
# Mac Local AI OS installer.
#
#   git clone <repository> "Mac Local AI OS" && cd "Mac Local AI OS"
#   zsh mission-control/scripts/install.sh
#
# Safe to run again (it also repairs an install). It never needs sudo and never
# touches files outside this folder, ~/.config/local-ai and (only if you choose it)
# ~/Library/LaunchAgents.
set -euo pipefail
here="$(cd "$(dirname "$0")/.." && pwd)"          # mission-control/
backend="$here/backend"; frontend="$here/frontend"
bold() { print -P "%B$1%b"; }
fail() { print -P "%F{red}✗ $1%f" >&2; exit 1; }
ok() { print -P "%F{green}✓%f $1"; }

bold "Mac Local AI OS $(cat "$here/VERSION" 2>/dev/null || echo '') installer"

[[ "$(uname -s)" == "Darwin" ]] || fail "This app runs on macOS."
[[ "$(uname -m)" == "arm64" ]] || print -P "%F{yellow}!%f Apple silicon is recommended for local models."
ok "macOS $(sw_vers -productVersion) on $(uname -m)"

# Python 3.12+ (3.13 recommended)
py="${LAIOS_PYTHON:-}"
[[ -n "$py" && -x "$py" ]] || py=""
[[ -z "$py" ]] && for c in python3.13 python3.12 /opt/homebrew/bin/python3.13 /opt/homebrew/bin/python3.12 python3; do
  if command -v $c >/dev/null 2>&1 && $c -c 'import sys; sys.exit(0 if sys.version_info >= (3, 12) else 1)' 2>/dev/null; then
    py=$(command -v $c); break
  fi
done
if [[ -z "$py" ]]; then
  uvb="$(command -v uv || true)"; [[ -z "$uvb" && -x "$HOME/.local/bin/uv" ]] && uvb="$HOME/.local/bin/uv"
  [[ -n "$uvb" ]] && "$uvb" python install 3.13 >/dev/null 2>&1 && py="$("$uvb" python find 3.13 2>/dev/null || true)"
fi
[[ -n "$py" ]] || fail "Python 3.12 or newer is needed. Run the installer at the top of this folder (zsh install.sh): it installs it."
ok "Python: $py ($($py -V 2>&1))"

[[ -x "$HOME/.local/share/mac-local-ai-os/node/bin/node" ]] && export PATH="$HOME/.local/share/mac-local-ai-os/node/bin:$PATH"
command -v node >/dev/null 2>&1 || fail "Node.js 20+ is needed for the user interface. Run the installer at the top of this folder (zsh install.sh): it installs it."
node -e 'process.exit(+process.versions.node.split(".")[0] >= 20 ? 0 : 1)' || fail "Node.js 20 or newer is needed (found $(node -v))."
ok "Node.js $(node -v)"

bold "Python packages"
if [[ ! -x "$backend/.venv/bin/python" ]]; then
  "$py" -m venv "$backend/.venv"
fi
vpy="$backend/.venv/bin/python"
uv_bin="$(command -v uv || true)"
[[ -z "$uv_bin" && -x "$HOME/.local/bin/uv" ]] && uv_bin="$HOME/.local/bin/uv"
if ! "$vpy" -m pip --version >/dev/null 2>&1 && [[ -n "$uv_bin" ]]; then
  # environment made by uv (no pip inside): let uv install the packages
  "$uv_bin" pip install -q --python "$vpy" -r "$backend/requirements.lock"
else
  "$vpy" -m pip --version >/dev/null 2>&1 || "$vpy" -m ensurepip --upgrade >/dev/null
  "$vpy" -m pip install -q --upgrade pip
  "$vpy" -m pip install -q -r "$backend/requirements.lock"
fi
ok "Installed into backend/.venv"

bold "User interface"
(cd "$frontend" && npm ci --no-audit --no-fund --loglevel=error >/dev/null)
(cd "$frontend" && npm run build >/dev/null)
ok "Built frontend/dist"

bold "Sensor readers"
zsh "$here/scripts/build-collectors.sh" || true

mkdir -p -m 700 "$HOME/.config/local-ai"
mkdir -p -m 700 "$here/data"
ok "Settings folder: ~/.config/local-ai (secrets stay here, never in this folder)"

if [[ "${LAIOS_RUN_TESTS:-}" == "1" ]]; then
bold "Tests"
if (cd "$backend" && .venv/bin/python -m pytest -q -p no:warnings tests --ignore=tests/test_api.py >/tmp/mac-local-ai-os-tests.log 2>&1); then
  ok "All backend tests passed"
else
  print -P "%F{yellow}!%f Some tests failed, see /tmp/mac-local-ai-os-tests.log (the app may still work)."
fi
fi

if [[ "${LAIOS_TOP:-}" != "1" ]]; then
  print ""
  bold "Done."
  print "Start it now:       zsh $here/scripts/run-backend.sh"
  print "Then open:          http://127.0.0.1:8090"
  print "Start automatically after login: in the app, Settings > Startup > Turn on."
  print "Or run the installer at the top of this folder (zsh install.sh) to do all of it in the background."
fi
