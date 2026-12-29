#!/bin/bash
# One-time setup (169G): let Local AI OS start/stop/restart its own launchd
# services (Splash, Open WebUI, Ollama ...) from the Services page.
#
#   sudo mission-control/scripts/install-service-control.sh
#
# The button on Services does the same through the macOS password window.
# It writes /etc/sudoers.d/local-ai-services-<user id> allowing ONLY these exact
# commands for your user, for services found in /Library/LaunchDaemons:
#   launchctl kickstart -k system/<label>
#   launchctl bootout system/<label>
#   launchctl bootstrap system /Library/LaunchDaemons/<label>.plist
# Remove it any time with: sudo rm /etc/sudoers.d/local-ai-services*
set -euo pipefail
if [[ $EUID -ne 0 ]]; then
  echo "Run with sudo: sudo \"$0\"" >&2; exit 1
fi
USER_NAME="${SUDO_USER:-${1:-}}"      # the app passes the name, sudo sets SUDO_USER
if [[ -z "$USER_NAME" || "$USER_NAME" == "root" ]]; then
  echo "Run it with sudo from your normal user account." >&2; exit 1
fi
if [[ ! "$USER_NAME" =~ ^[A-Za-z0-9_][A-Za-z0-9._-]*$ ]]; then
  echo "Unexpected user name: $USER_NAME" >&2; exit 1
fi
USER_ID=$(/usr/bin/id -u "$USER_NAME")   # one file per account, so accounts do not replace each other
cmds=()
for plist in /Library/LaunchDaemons/*.plist; do
  [[ "$plist" != *" "* ]] || continue
  name=$(basename "$plist" | tr 'A-Z' 'a-z')
  case "$name" in
    com.local.*|*splash*|*openwebui*|*open-webui*|*ollama*|*lmstudio*|*local-ai*|*localai*) ;;
    *) continue ;;
  esac
  label=$(/usr/libexec/PlistBuddy -c "Print :Label" "$plist" 2>/dev/null || true)
  [[ "$label" =~ ^[A-Za-z0-9._-]+$ ]] || continue
  cmds+=("/bin/launchctl kickstart -k system/$label")
  cmds+=("/bin/launchctl bootout system/$label")
  cmds+=("/bin/launchctl bootstrap system $plist")
  echo "  + $label"
done
if [[ ${#cmds[@]} -eq 0 ]]; then
  echo "No Local AI services found in /Library/LaunchDaemons." >&2; exit 1
fi
rule="$USER_NAME ALL=(root) NOPASSWD: $(IFS=,; echo "${cmds[*]}" | sed 's/,/, /g')"
tmp=$(mktemp)
echo "# Local AI OS service control (created $(date))" > "$tmp"
echo "$rule" >> "$tmp"
/usr/sbin/visudo -cf "$tmp" >/dev/null
install -m 0440 -o root -g wheel "$tmp" "/etc/sudoers.d/local-ai-services-$USER_ID"
rm -f "$tmp"
echo "Done. Local AI OS can now control these services from the Services page."
