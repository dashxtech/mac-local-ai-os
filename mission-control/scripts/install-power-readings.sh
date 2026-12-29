#!/bin/bash
# One-time setup for the power readings (CPU, GPU and Neural Engine watts, core
# activity, electricity cost). macOS gives these numbers only to an administrator.
#
#   sudo mission-control/scripts/install-power-readings.sh
#
# The button on Mac > Hardware does the same through the macOS password window.
# It writes /etc/sudoers.d/mission-control-powermetrics-<user id>, which lets your user run
# ONLY this one read-only command without a password, with exactly these options:
#   /usr/bin/powermetrics --samplers cpu_power,gpu_power,ane_power,thermal
#     --format plist -i 2000 -n -1 -b 0
# The app works without it; only the power readings stay empty.
# Remove it any time with: sudo rm /etc/sudoers.d/mission-control-powermetrics*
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
# keep in step with COMMAND in collectors/powermetrics/stable-v2/supervisor_config.py
rule="$USER_NAME ALL=(root) NOPASSWD: /usr/bin/powermetrics --samplers cpu_power\\,gpu_power\\,ane_power\\,thermal --format plist -i 2000 -n -1 -b 0"
tmp=$(mktemp)
trap 'rm -f "$tmp"' EXIT
echo "# Mac Local AI OS power readings (created $(date))" > "$tmp"
echo "$rule" >> "$tmp"
/usr/sbin/visudo -cf "$tmp" >/dev/null
install -m 0440 -o root -g wheel "$tmp" "/etc/sudoers.d/mission-control-powermetrics-$USER_ID"
echo "Done. Power readings appear in the app within a minute (Mac > Hardware)."
