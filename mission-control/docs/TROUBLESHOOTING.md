# Troubleshooting

**"Port 8090 is already in use"**
Another copy is running: Ctrl+C in its Terminal, or, if it runs in the background, use
Settings > Startup. `lsof -nP -iTCP:8090 -sTCP:LISTEN` shows which process holds the port.

**The app does not start after login**
Settings > Startup shows the reason. Most often macOS blocks access to the Documents
folder: add the listed program under Privacy & Security > Full Disk Access. Logs:
`~/Library/Logs/MacLocalAIOS/backend.log` and `backend-error.log`.

**No power readings or electricity cost**
They need a one-time setup: press **Set up power readings** on Mac > Hardware, or run
`sudo mission-control/scripts/install-power-readings.sh`, see
[INSTALL.md](INSTALL.md#5-power-readings-optional).

**AI Engine is empty, or "No local engine connected yet"**
No engine is running. Connections > Local AI engines shows what is installed, with Open or
Start, or the Terminal command for an engine installed without its app.

**"Operation not permitted" when started from Terminal**
Give Terminal Full Disk Access (Privacy & Security > Full Disk Access) or move the app out
of Documents.

**Local model shows as unreachable**
Check the Splash / Ollama service on the Services page, and the address in
`~/.config/local-ai/mission-control.json`. Services that listen on a LAN address are found
automatically.

**Claude Code or Codex shows "not installed" or "sign in needed"**
Connections > Your AI subscriptions: Install / Sign in open Terminal with the official
command. If the program is in an unusual place, set its path there.

**The UI looks old after an update**
Reload the page. The backend rebuilds the UI at start when the source is newer.

**A database problem is reported**
Settings > Databases > Check integrity. Restore the copy from `data/upgrade-backups/` or a
backup (Backups > Restore). Before restoring, the current data is kept aside.

**Recovery check fails**
Open Backups to see which check failed (checksum, files, databases, settings). Make a new
backup; if it fails again, check free disk space on the backup destination.

**Reset everything**
Stop the app, move `mission-control/data` somewhere else, start again. Settings and keys in
`~/.config/local-ai` and the Keychain stay.
