#!/bin/sh
# Mac Local AI OS: install the node agent on this machine (Linux or macOS).
# Use the command from Nodes > Add node in the app; it downloads this file from
# your Mac and passes the address and the one-time code.
#
# Linux: files in /opt/local-ai-node, systemd service "local-ai-node" that runs as
#        its own user without rights to change the system. Asks for sudo if needed.
# macOS: files in ~/.local/share/local-ai-node, LaunchAgent of the signed-in user.
# Both get an uninstall.sh next to the agent.
set -eu
umask 022

SERVICE=local-ai-node
LABEL=com.dashx.local-ai-node

say() { printf '%s\n' "$*"; }
die() { printf '\nNot installed: %s\n' "$*" >&2; exit 1; }

ca_certificate() {
  cat <<'CERT'
@@CA_CERTIFICATE@@
CERT
}

usage() {
  say "Options: --server https://<mac>:8443 --code <code> [--name <name>] [--serve-url <url>|none]"
}

as_root() {
  if [ "$(id -u)" = 0 ]; then "$@"; else sudo "$@"; fi
}

check_python() {
  if [ "$OS" = Darwin ] && ! xcode-select -p >/dev/null 2>&1; then
    die "Python 3 is missing. Run: xcode-select --install   and then this command again."
  fi
  # Prefer the system Python: one from a home folder cannot be read by the service user.
  PY=python3
  if [ -x /usr/bin/python3 ]; then PY=/usr/bin/python3; fi
  command -v "$PY" >/dev/null 2>&1 ||
    die "Python 3 is missing. Install it (Debian/Ubuntu: apt install python3, Fedora/RHEL: dnf install python3) and run this command again."
  "$PY" -c 'import sys; sys.exit(sys.version_info < (3, 8))' || die "Python 3.8 or newer is needed ($("$PY" -V 2>&1) found)."
  PYTHON=$("$PY" -c 'import sys; print(sys.executable)')
}

install_linux() {
  DIR=/opt/$SERVICE
  STATE=/var/lib/$SERVICE
  [ "$(id -u)" = 0 ] || command -v sudo >/dev/null 2>&1 || die "run this command as root (sudo is not installed)."
  if ! command -v systemctl >/dev/null 2>&1 || ! [ -d /run/systemd/system ]; then
    die "this Linux does not use systemd."
  fi
  if ! id "$SERVICE" >/dev/null 2>&1; then
    as_root useradd --system --user-group --home-dir "$STATE" --no-create-home --shell /usr/sbin/nologin "$SERVICE"
  fi
  as_root mkdir -p "$DIR"
  as_root install -d -m 700 -o "$SERVICE" -g "$SERVICE" "$STATE"
  as_root install -m 644 "$TMP/local_ai_node.py" "$DIR/local_ai_node.py"
  as_root install -m 644 "$TMP/ca.crt" "$DIR/ca.crt"

  cat > "$TMP/unit" <<UNIT
[Unit]
Description=Mac Local AI OS node agent
After=network-online.target
Wants=network-online.target

[Service]
User=$SERVICE
Environment=LOCAL_AI_NODE_DIR=$STATE
ExecStart="$PYTHON" -u $DIR/local_ai_node.py
Restart=on-failure
RestartSec=15
NoNewPrivileges=yes
ProtectSystem=strict
ProtectHome=read-only
PrivateTmp=yes
ReadWritePaths=$STATE

[Install]
WantedBy=multi-user.target
UNIT
  cat > "$TMP/uninstall" <<UNINSTALL
#!/bin/sh
# Removes the Mac Local AI OS node agent. Run with sudo.
[ "\$(id -u)" = 0 ] || { echo "Run with sudo."; exit 1; }
systemctl disable --now $SERVICE
rm -f /etc/systemd/system/$SERVICE.service
systemctl daemon-reload
userdel $SERVICE
rm -rf $STATE $DIR
echo "Node agent removed. Remove the node on the Nodes page too."
UNINSTALL
  as_root install -m 644 "$TMP/unit" "/etc/systemd/system/$SERVICE.service"
  as_root install -m 755 "$TMP/uninstall" "$DIR/uninstall.sh"

  say "Connecting to $SERVER ..."
  # Enroll as the service user, so the token file belongs to it.
  set -- "$PYTHON" "$DIR/local_ai_node.py" --once --server "$SERVER" --ca "$DIR/ca.crt" --code "$CODE" --name "$NAME" "$@"
  if [ "$(id -u)" = 0 ]; then
    setpriv --reuid "$SERVICE" --regid "$SERVICE" --clear-groups env HOME="$STATE" LOCAL_AI_NODE_DIR="$STATE" "$@" || die "nothing was started. See the message above."
  else
    (cd / && sudo -u "$SERVICE" env HOME="$STATE" LOCAL_AI_NODE_DIR="$STATE" "$@") || die "nothing was started. See the message above."
  fi
  as_root systemctl daemon-reload
  as_root systemctl enable "$SERVICE" >/dev/null 2>&1
  as_root systemctl restart "$SERVICE"
  sleep 2
  systemctl is-active --quiet "$SERVICE" || die "the service did not start. See: journalctl -u $SERVICE"
  say ""
  say "Done. This machine is now a node and reconnects after every restart."
  say "Status: systemctl status $SERVICE      Remove: sudo $DIR/uninstall.sh"
}

install_macos() {
  [ "$(id -u)" != 0 ] || die "on a Mac run this command without sudo."
  DIR=$HOME/.local/share/$SERVICE
  PLIST=$HOME/Library/LaunchAgents/$LABEL.plist
  DOMAIN=gui/$(id -u)
  mkdir -p "$DIR" "$HOME/Library/LaunchAgents"
  cp "$TMP/local_ai_node.py" "$TMP/ca.crt" "$DIR/"

  say "Connecting to $SERVER ..."
  LOCAL_AI_NODE_DIR="$DIR/state" "$PYTHON" "$DIR/local_ai_node.py" --once --server "$SERVER" --ca "$DIR/ca.crt" \
    --code "$CODE" --name "$NAME" "$@" || die "nothing was started. See the message above."

  # plistlib writes the paths with correct escaping.
  "$PYTHON" - "$PLIST" "$LABEL" "$PYTHON" "$DIR" <<'PY'
import plistlib, sys
path, label, python, folder = sys.argv[1:]
with open(path, "wb") as f:
    plistlib.dump({"Label": label, "ProgramArguments": [python, "-u", folder + "/local_ai_node.py"],
                   "EnvironmentVariables": {"LOCAL_AI_NODE_DIR": folder + "/state",
                                            "PATH": "/usr/bin:/bin:/usr/sbin:/sbin"},
                   "RunAtLoad": True, "KeepAlive": {"SuccessfulExit": False}, "ThrottleInterval": 15,
                   "StandardOutPath": folder + "/agent.log", "StandardErrorPath": folder + "/agent.log"}, f)
PY
  cat > "$DIR/uninstall.sh" <<UNINSTALL
#!/bin/sh
# Removes the Mac Local AI OS node agent.
launchctl bootout "$DOMAIN/$LABEL"
rm -f "$PLIST"
rm -rf "$DIR"
echo "Node agent removed. Remove the node on the Nodes page too."
UNINSTALL
  chmod 755 "$DIR/uninstall.sh"
  # Replace a running agent only now, so a failed install leaves it working.
  launchctl bootout "$DOMAIN/$LABEL" 2>/dev/null || true
  # bootout finishes in the background; the first try can come too early.
  launchctl bootstrap "$DOMAIN" "$PLIST" 2>/dev/null || { sleep 2; launchctl bootstrap "$DOMAIN" "$PLIST"; } ||
    die "the background service did not start. See $DIR/agent.log"
  say ""
  say "Done. This Mac is now a node and reconnects after every sign-in."
  say "Remove: $DIR/uninstall.sh"
}

# Everything runs from main, so a download that breaks off half way does nothing.
main() {
  SERVER= CODE= NAME= SERVE_URL=
  while [ $# -gt 0 ]; do
    case $1 in
      --server|--code|--name|--serve-url)
        [ $# -ge 2 ] || { usage; die "$1 needs a value."; }
        case $1 in
          --server) SERVER=$2 ;; --code) CODE=$2 ;; --name) NAME=$2 ;; --serve-url) SERVE_URL=$2 ;;
        esac
        shift 2 ;;
      *) usage; die "unknown option $1" ;;
    esac
  done
  [ -n "$SERVER" ] && [ -n "$CODE" ] || { usage; die "copy the whole command from Nodes > Add node."; }
  [ -n "$NAME" ] || NAME=$(hostname | cut -d. -f1)
  OS=$(uname -s)
  case $OS in Linux|Darwin) ;; *) die "$OS is not supported, only Linux and macOS." ;; esac
  check_python

  TMP=$(mktemp -d)
  trap 'rm -rf "$TMP"' EXIT
  trap 'exit 1' INT TERM
  ca_certificate > "$TMP/ca.crt"
  say "Downloading the node agent from $SERVER ..."
  curl -fsS --noproxy '*' --cacert "$TMP/ca.crt" "$SERVER/api/v1/node-agent/script" -o "$TMP/local_ai_node.py" ||
    die "could not download the agent from $SERVER."

  set --
  [ -z "$SERVE_URL" ] || set -- --serve-url "$SERVE_URL"
  if [ "$OS" = Darwin ]; then install_macos "$@"; else install_linux "$@"; fi
}

main "$@"
