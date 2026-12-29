#!/bin/zsh
# Mac Local AI OS: install with one command.
#
#   curl -fsSL https://raw.githubusercontent.com/dashxtech/mac-local-ai-os/main/install.sh | zsh
#
# or, in a folder you already have:   zsh install.sh
#
# What it does: checks the Mac, installs what is missing without Homebrew
# (Apple's Command Line Tools, uv with Python 3.13, Node.js from nodejs.org, the
# Hugging Face command hf), downloads Mac Local AI OS to ~/Mac Local AI OS (or updates
# it; when started from inside an existing copy it uses that copy as it is),
# installs everything (Python environment, app build, sensor readers), stops a
# copy that was started by hand in Terminal, starts it in the background after
# every login and opens it in your browser. Nothing needs sudo; macOS shows one
# window for the Command Line Tools on a new Mac. Run it again any time to update
# or repair. AI engines and models are chosen afterwards in the app's setup window.
#
# Options (environment variables):
#   LAIOS_DIR=/path       install folder (default: ~/Mac Local AI OS)
#   LAIOS_REPO=url        git repository to install from
#   LAIOS_NO_OPEN=1       do not open the browser at the end (the Mac app does it itself)
#   LAIOS_NO_SERVICE=1    do not start it after login (start it yourself with `laios start`)
set -euo pipefail

REPO="${LAIOS_REPO:-https://github.com/dashxtech/mac-local-ai-os.git}"
DIR="${LAIOS_DIR:-$HOME/Mac Local AI OS}"
IN_PLACE=0
# The Mac app (.dmg) carries the source of its own version next to this script.
BUNDLE=""
[[ -f "$0" && -f "${0:A:h}/source.bundle" ]] && BUNDLE="${0:A:h}/source.bundle"
# Started as a file inside an existing copy (not piped from curl): use that copy.
if [[ -z "${LAIOS_DIR:-}" && -f "$0" && -f "${0:A:h}/mission-control/scripts/install.sh" ]]; then
  DIR="${0:A:h}"
  IN_PLACE=1
fi

bold() { print -P "%B$1%b"; }
ok() { print -P "%F{green}✓%f $1"; }
warn() { print -P "%F{yellow}!%f $1"; }
fail() { print -P "%F{red}✗ $1%f" >&2; exit 1; }

bold "Mac Local AI OS installer"
[[ "$(uname -s)" == "Darwin" ]] || fail "Mac Local AI OS runs on macOS."
if [[ "$(uname -m)" == "arm64" ]]; then
  ok "Apple silicon Mac, macOS $(sw_vers -productVersion)"
else
  warn "Intel Mac: local models run slowly and MLX engines do not work; Ollama and cloud subscriptions do."
fi

# Command Line Tools give git and swift (sensor readers). On a new Mac macOS
# shows its own install window; we wait here until it has finished.
if ! xcode-select -p >/dev/null 2>&1; then
  bold "Installing Apple's Command Line Tools"
  xcode-select --install >/dev/null 2>&1 || true
  print "A macOS window asks to install them: click Install (it takes a few minutes)."
  for i in {1..240}; do
    xcode-select -p >/dev/null 2>&1 && break
    sleep 10
  done
  xcode-select -p >/dev/null 2>&1 || fail "The Command Line Tools are still missing. Run: xcode-select --install, then this installer again."
fi
ok "Command Line Tools"

# Everything below goes to your own folders (~/.local), so nothing needs sudo.
LOCAL_BIN="$HOME/.local/bin"
mkdir -p "$LOCAL_BIN"
export PATH="$LOCAL_BIN:$PATH"
SHARE="$HOME/.local/share/mac-local-ai-os"

# uv: installs Python and Python tools
uv_bin="$(command -v uv || true)"
if [[ -z "$uv_bin" ]]; then
  bold "Installing uv (Python manager)"
  curl -LsSf https://astral.sh/uv/install.sh | env UV_PRINT_QUIET=1 sh >/dev/null
  uv_bin="$LOCAL_BIN/uv"
  [[ -x "$uv_bin" ]] || fail "uv could not be installed. Check the internet connection and run this installer again."
fi
ok "uv $("$uv_bin" --version 2>/dev/null | awk '{print $2}')"

# Python 3.12+ (a Python you already have is used; else uv installs 3.13)
LAIOS_PYTHON=""
for c in python3.13 python3.12 /opt/homebrew/bin/python3.13 /opt/homebrew/bin/python3.12 /usr/local/bin/python3.13; do
  if command -v $c >/dev/null 2>&1 && $c -c 'import sys; sys.exit(0 if sys.version_info >= (3, 12) else 1)' 2>/dev/null; then
    LAIOS_PYTHON="$(command -v $c)"; break
  fi
done
if [[ -z "$LAIOS_PYTHON" ]]; then
  bold "Installing Python 3.13 with uv"
  "$uv_bin" python install 3.13 >/dev/null 2>&1 || fail "uv could not install Python 3.13."
  LAIOS_PYTHON="$("$uv_bin" python find 3.13)"
fi
export LAIOS_PYTHON
ok "Python $("$LAIOS_PYTHON" -c 'import platform; print(platform.python_version())')"

# Hugging Face command (hf): My Local Models downloads models with it
if ! command -v hf >/dev/null 2>&1; then
  bold "Installing the Hugging Face command (hf) with uv"
  "$uv_bin" tool install --quiet "huggingface_hub[cli]" >/dev/null 2>&1 \
    || "$uv_bin" tool upgrade --quiet huggingface_hub >/dev/null 2>&1 || true
fi
command -v hf >/dev/null 2>&1 && ok "Hugging Face command: hf" || warn "The hf command could not be installed (model downloads from Hugging Face will ask for it)."

# Node.js 20+ (builds the user interface; also used by some AI command-line tools)
node_ok() { command -v node >/dev/null 2>&1 && node -e 'process.exit(+process.versions.node.split(".")[0] >= 20 ? 0 : 1)' 2>/dev/null; }
if ! node_ok; then
  bold "Installing Node.js (LTS) from nodejs.org"
  arch="$( [[ "$(uname -m)" == "arm64" ]] && echo arm64 || echo x64 )"
  base="https://nodejs.org/dist/latest-v22.x"
  sums="$(curl -fsSL "$base/SHASUMS256.txt")" || fail "Could not reach nodejs.org."
  line="$(print -r -- "$sums" | grep -E " node-v[0-9.]+-darwin-$arch\.tar\.gz$" | head -1)"
  [[ -n "$line" ]] || fail "No Node.js download for this Mac was found."
  sum="${line%% *}"; file="${line##* }"
  tmp="$(mktemp -d)"
  curl -fsSL "$base/$file" -o "$tmp/$file" || fail "Node.js download failed."
  [[ "$(shasum -a 256 "$tmp/$file" | awk '{print $1}')" == "$sum" ]] || { rm -rf "$tmp"; fail "The Node.js download did not match its checksum."; }
  mkdir -p "$SHARE"
  rm -rf "$SHARE/node.new"
  mkdir "$SHARE/node.new"
  tar -xzf "$tmp/$file" -C "$SHARE/node.new" --strip-components 1
  rm -rf "$SHARE/node" "$tmp"
  mv "$SHARE/node.new" "$SHARE/node"
  for b in node npm npx corepack; do ln -sf "$SHARE/node/bin/$b" "$LOCAL_BIN/$b"; done
  hash -r
  node_ok || fail "Node.js could not be installed."
fi
ok "Node.js $(node -v)"

# ~/.local/bin (and npm's global tools) in new Terminal windows too
for rc in "$HOME/.zprofile"; do
  if ! grep -q "mac-local-ai-os PATH" "$rc" 2>/dev/null; then
    print '\n# mac-local-ai-os PATH\nexport PATH="$HOME/.local/bin:$HOME/.local/share/mac-local-ai-os/node/bin:$PATH"' >> "$rc"
  fi
done

if [[ "$IN_PLACE" == "1" ]]; then
  bold "Using this copy: $DIR"
elif [[ -d "$DIR/.git" && -n "$BUNDLE" ]]; then
  # a newer Mac app was opened over an existing copy: move that copy to its version
  bold "Updating $DIR"
  if ! git -C "$DIR" fetch --quiet "$BUNDLE" main; then
    warn "Could not read the new version; repairing the copy that is here."
  elif git -C "$DIR" merge-base --is-ancestor FETCH_HEAD HEAD 2>/dev/null; then
    ok "This version is already here"
  elif ! git -C "$DIR" diff --quiet HEAD; then
    warn "Files of the app were changed on this Mac, so it was not updated. Repairing the copy that is here."
  elif git -C "$DIR" merge --quiet --ff-only FETCH_HEAD >/dev/null 2>&1; then
    ok "Updated to $(git -C "$DIR" rev-parse --short HEAD)"
  elif (( $(git -C "$DIR" log -1 --format=%ct FETCH_HEAD) > $(git -C "$DIR" log -1 --format=%ct HEAD) )); then
    git -C "$DIR" branch "before-update-$(date +%Y%m%d-%H%M%S)"        # the old version stays reachable
    git -C "$DIR" reset --quiet --hard FETCH_HEAD
    ok "Updated to $(git -C "$DIR" rev-parse --short HEAD)"
  else
    ok "A newer version is already here"
  fi
elif [[ -d "$DIR/.git" ]]; then
  bold "Updating $DIR"
  git -C "$DIR" pull --ff-only || warn "Could not download an update; repairing the copy that is here."
else
  [[ -e "$DIR" ]] && fail "$DIR exists but is not a Mac Local AI OS folder. Move it away or set LAIOS_DIR."
  bold "Downloading to $DIR"
  # into a side folder first, so a stopped download never leaves half a copy behind
  rm -rf "$DIR.download"
  if [[ -n "$BUNDLE" ]]; then
    git clone --quiet --branch main "$BUNDLE" "$DIR.download"
    git -C "$DIR.download" remote set-url origin "$REPO"      # later updates come from GitHub
  else
    git clone --depth 50 "$REPO" "$DIR.download"
  fi
  mv "$DIR.download" "$DIR"
fi
ok "Source in $DIR"

LAIOS_TOP=1 zsh "$DIR/mission-control/scripts/install.sh"

# the laios command (status, start, stop, logs, update ...)
chmod +x "$DIR"/mission-control/scripts/laios "$DIR"/mission-control/scripts/*.sh 2>/dev/null || true
for bin in /opt/homebrew/bin /usr/local/bin "$LOCAL_BIN"; do
  if [[ -d "$bin" && -w "$bin" ]]; then
    ln -sf "$DIR/mission-control/scripts/laios" "$bin/laios"
    ok "Command: laios (try: laios status)"
    break
  fi
done

LABEL="com.dashx.mac-local-ai-os"

# A copy started by hand (run-backend.sh / run-frontend.sh in a Terminal window)
# holds the ports; stop it so the background service can take over.
stop_terminal_copies() {
  local svc_pid pid cmd parent pcmd
  svc_pid="$( (launchctl print "gui/$(id -u)/$LABEL" 2>/dev/null || true) | awk '/^[[:space:]]*pid = /{print $3; exit}')" || svc_pid=""
  for port in 8090 5173; do
    for pid in $(lsof -nP -t -iTCP:$port -sTCP:LISTEN 2>/dev/null || true); do
      [[ "$pid" == "$svc_pid" ]] && continue
      cmd="$(ps -o command= -p "$pid" 2>/dev/null)"
      case "$cmd" in
        *run.py*|*app.serve*|*uvicorn*|*vite*|*node*)
          parent="$(ps -o ppid= -p "$pid" 2>/dev/null | tr -d ' ')"
          pcmd="$(ps -o command= -p "$parent" 2>/dev/null)"
          # the run-*.sh wrapper may restart its child: stop the wrapper first
          if [[ "$pcmd" == *run-backend.sh* || "$pcmd" == *run-frontend.sh* || "$pcmd" == *npm* ]]; then kill "$parent" 2>/dev/null || true; fi
          if kill "$pid" 2>/dev/null; then ok "Stopped the copy started in Terminal (port $port)"; fi
          ;;
        *) warn "Port $port is used by another program: $cmd" ;;
      esac
    done
  done
  for i in {1..15}; do
    lsof -nP -t -iTCP:8090 -sTCP:LISTEN >/dev/null 2>&1 || break
    if [[ -n "$svc_pid" ]] && (lsof -nP -t -iTCP:8090 -sTCP:LISTEN 2>/dev/null | grep -qx "$svc_pid"); then break; fi
    sleep 1
  done
  return 0
}

if [[ "${LAIOS_NO_SERVICE:-}" != "1" ]]; then
  bold "Starting in the background"
  stop_terminal_copies
  (cd "$DIR/mission-control/backend" && .venv/bin/python -c \
    "from app.system import launchagent; launchagent.install()") \
    && ok "Starts by itself after every login (Settings > Startup to turn off)" \
    || warn "Could not register the login item; start it with: zsh \"$DIR/mission-control/scripts/run-backend.sh\""
  LOGDIR="$HOME/Library/Logs/MacLocalAIOS"
  healthy() { curl -fsS --max-time 3 http://127.0.0.1:8090/api/v1/health >/dev/null 2>&1; }
  wait_healthy() { local i; for i in {1..$1}; do healthy && return 0; sleep 1; done; return 1; }
  blocked() { tail -n 80 "$LOGDIR/backend-error.log" "$LOGDIR/backend.log" 2>/dev/null | grep -q "Operation not permitted"; }
  protected() { [[ "$DIR" == "$HOME/Documents"* || "$DIR" == "$HOME/Desktop"* || "$DIR" == "$HOME/Downloads"* || "$DIR" == "$HOME/Library/Mobile Documents"* ]]; }

  if ! wait_healthy 45 && { blocked || protected; }; then
    # macOS asks before a background app may read Documents/Desktop/Downloads.
    # A script cannot grant that; we open the right places and wait for you.
    py="$(cd "$DIR/mission-control/backend" && .venv/bin/python -c 'from app.system import launchagent; print(launchagent.access_programs()[0])' 2>/dev/null || true)"
    for attempt in 1 2 3; do
      print ""
      bold "One permission is needed"
      print "Mac Local AI OS is in a folder that macOS protects ($DIR)."
      print "Allow Python to read it, so the app can run in the background:"
      print "  1. In the System Settings window that opens: Privacy & Security > Full Disk Access."
      print "  2. Drag the selected file ${py:t} from the Finder window into that list"
      print "     (or click +, press Cmd+Shift+G and paste: $py)"
      print "  3. Make sure its switch is on."
      open "x-apple.systempreferences:com.apple.settings.PrivacySecurity.extension?Privacy_AllFiles" 2>/dev/null \
        || open "x-apple.systempreferences:com.apple.preference.security?Privacy_AllFiles" 2>/dev/null || true
      [[ -n "$py" ]] && open -R "$py" 2>/dev/null || true
      print -n "Press Enter when it is switched on (or type s and Enter to skip): "
      answer=""
      read -r answer < /dev/tty || answer="s"
      [[ "$answer" == [sS]* ]] && break
      : > "$LOGDIR/backend-error.log" 2>/dev/null || true
      launchctl kickstart -k "gui/$(id -u)/$LABEL" >/dev/null 2>&1 || true
      print "Starting again…"
      if wait_healthy 45; then break; fi
      blocked && warn "macOS still blocks it. Check that ${py:t} is in the list and switched on." \
              || warn "Not answering yet."
    done
  fi
  if healthy; then
    ok "Running at http://127.0.0.1:8090"
    [[ "${LAIOS_NO_OPEN:-}" == "1" ]] || open "http://127.0.0.1:8090" || true
  else
    warn "Not running yet. See: laios status (and laios logs)"
  fi
fi

if [[ "${LAIOS_NO_SERVICE:-}" != "1" ]]; then
  print ""
  zsh "$DIR/mission-control/scripts/laios" status || true
fi

# Add-ons: voices, speech recognition, Linux sandbox... in one go.
#   LAIOS_EXTRAS=recommended | none | "1 3" | voice_input,natural_voice,sandbox,browser
if [[ "${LAIOS_NO_SERVICE:-}" != "1" && "${LAIOS_EXTRAS:-}" != "none" ]] \
   && curl -fsS --max-time 3 http://127.0.0.1:8090/api/v1/health >/dev/null 2>&1; then
  print ""
  bold "Add-ons (optional)"
  zsh "$DIR/mission-control/scripts/laios" extras list || true
  choice="${LAIOS_EXTRAS:-}"
  [[ -z "$choice" && "${LAIOS_FROM_APP:-}" == "1" ]] && choice="n"      # no Terminal to ask in
  if [[ -z "$choice" ]]; then
    print -n "Press Enter to install the recommended ones, type numbers (e.g. 1 3) for some, or n for none: "
    read -r choice < /dev/tty 2>/dev/null || choice="n"
    [[ -z "$choice" ]] && choice="recommended"
  fi
  if [[ "$choice" == [nN]* ]]; then
    print "Skipped. Later: laios extras install, or in the app: Settings > Add-ons."
  else
    zsh "$DIR/mission-control/scripts/laios" extras install "$choice" || true
  fi
fi

print ""
if [[ ! -e /etc/sudoers.d/mission-control-powermetrics-$(id -u) ]]; then
  print "Optional: to see CPU and GPU power and the electricity cost, press Set up power readings on Mac > Hardware, or run this once:"
  print "  sudo \"$DIR/mission-control/scripts/install-power-readings.sh\""
  print ""
fi
print "You can close this Terminal window: Mac Local AI OS keeps running in the background."
bold "Done. The setup window in the app installs a local AI engine and a model that fits this Mac."
