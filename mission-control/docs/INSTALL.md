# Installation and updates

## 1. Install (recommended)

[Download the .dmg](https://github.com/dashxtech/mac-local-ai-os/releases/latest/download/Mac-Local-AI-OS.dmg),
drag **Mac Local AI OS** onto **Applications** and open it. The first launch installs everything
and shows its progress; the log is in `~/Library/Logs/Mac Local AI OS/install.log`.

Or do the same in Terminal:

```sh
curl -fsSL https://raw.githubusercontent.com/dashxtech/mac-local-ai-os/main/install.sh | zsh
```

It needs macOS 14 or newer (Apple silicon recommended) and never uses `sudo`. It installs
what is missing (Command Line Tools, uv with Python 3.13, Node.js, `hf`), downloads the app to
`~/Mac Local AI OS`, builds it, starts it in the background after every login and opens it.
With this you can skip steps 2 to 4. Run it again at any time to update or repair.

## 2. Install by hand

| Needed | How to get it |
|---|---|
| git and Swift | `xcode-select --install` |
| Python 3.12 or 3.13 | `uv python install 3.13` or python.org |
| Node.js 20 or newer | nodejs.org |
| A local model server (optional at first) | Splash, Ollama, LM Studio or any OpenAI-compatible server |

```sh
cd ~
git clone https://github.com/dashxtech/mac-local-ai-os.git "Mac Local AI OS"
cd "Mac Local AI OS"
zsh mission-control/scripts/install.sh
```

Your home folder is the best place. In Documents, Desktop or Downloads macOS blocks
background programs until you allow them (step 4).

The installer checks the requirements, creates `mission-control/backend/.venv`, installs
the pinned Python packages (`requirements.lock`), installs and builds the UI and creates
`~/.config/local-ai` (mode 700). It never uses `sudo`, and you can run it again at any time
to repair an install. To run the backend tests too, add `LAIOS_RUN_TESTS=1` in front.

## 3. Start

```sh
zsh mission-control/scripts/run-backend.sh
```

Open <http://127.0.0.1:8090>. The backend serves the app and the API on that one address.
If the UI source is newer than the build, it is rebuilt automatically at start.

For UI development there is also `scripts/run-frontend.sh` (Vite on :5173 with live reload).

## 4. Start after login (recommended)

In the app: **Settings > Startup > Turn on**. This installs a per-user LaunchAgent
(`~/Library/LaunchAgents/com.dashx.mac-local-ai-os.plist`). The copy running in Terminal
hands over to the background copy within a few seconds; you can close Terminal.
From then on the app starts after every login (also after a restart and FileVault
unlock) and restarts itself after a crash. Logs: `~/Library/Logs/MacLocalAIOS/`.

**If the app lives in Documents** (or Desktop / Downloads), macOS blocks background
programs from reading it until you allow them. Settings > Startup shows this and shows what
to add under **System Settings > Privacy & Security > Full Disk Access**
(the Python program of the app). The service retries by itself and starts
as soon as access is allowed.

## 5. Power readings (optional)

macOS gives CPU, GPU and Neural Engine power only to an administrator. To see them, and
the electricity cost of local models, open **Mac > Hardware** and press **Set up power
readings** (macOS asks for an administrator password), or run this once in the app folder:

```sh
sudo mission-control/scripts/install-power-readings.sh
```

It lets your user run one read-only `powermetrics` command, with fixed options, without a
password. Everything else works without it. Each macOS account that uses the app needs its
own setup. Remove it with `sudo rm /etc/sudoers.d/mission-control-powermetrics*`.

## 6. Connect your models

* **Local server**: set the address in `~/.config/local-ai/mission-control.json`
  (`{"splash_url": "http://127.0.0.1:8000"}`) or add it on **Connections** as an
  OpenAI-compatible connection.
* **Claude Code / Codex**: install the official CLI and sign in with your plan
  (Connections > Your AI subscriptions has Install and Sign in buttons).
* **Cloud APIs**: add the key in **Connections > API Vault** (stored in the macOS Keychain), then a
  connection that uses it. Policies decide what may be sent to the cloud.

## 7. Updates

**Settings > Updates > Check for updates.** An update:

1. stops if files were changed on this Mac (nothing of yours is overwritten),
2. downloads the new version (`git pull --ff-only`),
3. updates Python and UI packages if they changed and rebuilds the UI,
4. restarts; at the first start of the new version every database is copied to
   `data/upgrade-backups/` before any table is upgraded (the last 5 copies are kept).

## 8. Move to another Mac

1. **Settings > Export / import > Export to a file** (settings, connections without keys,
   agents, workflows).
2. On the new Mac: install, then **Import a file…** and pick what to bring over.
3. For all data (chats, knowledge, history) use **Backups**: make a backup, copy it, and
   restore it on the new Mac. API keys are re-entered in Connections > API Vault.

## 9. Uninstall

1. Settings > Startup > Turn off (or `launchctl bootout gui/$(id -u)/com.dashx.mac-local-ai-os`
   and delete the plist).
2. Delete the app folder and **Mac Local AI OS** in Applications. Optional: `~/.config/local-ai`, `~/Library/Logs/MacLocalAIOS`,
   the Keychain items named "Local AI OS: …", and
   `sudo rm /etc/sudoers.d/mission-control-powermetrics*` if you set up power readings.
