import os
from pathlib import Path

APP_NAME = "Mac Local AI OS"

# mission-control/ (this file is mission-control/backend/app/core/config.py)
BASE_DIR = Path(__file__).resolve().parents[3]

try:
    APP_VERSION = (BASE_DIR / "VERSION").read_text().strip() or "0.0.0"
except OSError:
    APP_VERSION = "0.0.0"
COLLECTORS_DIR = BASE_DIR / "collectors"

# Runtime data (SQLite, audit logs). Lives next to the code by default,
# so the whole project stays in one folder. Override for tests or a
# different disk with LOCAL_AI_DATA_DIR.
DATA_DIR = Path(
    os.environ.get("LOCAL_AI_DATA_DIR", BASE_DIR / "data")
).expanduser()

# Secrets and model profiles stay outside the project folder on purpose,
# so they are never copied into project backups or version control.
CONFIG_DIR = Path(
    os.environ.get("LOCAL_AI_CONFIG_DIR", Path.home() / ".config/local-ai")
).expanduser()

# Optional settings file (portable defaults for other Macs):
#   ~/.config/local-ai/mission-control.json  {"splash_url": "http://..."}
SETTINGS_FILE = CONFIG_DIR / "mission-control.json"


def _settings():
    try:
        import json
        return json.loads(SETTINGS_FILE.read_text())
    except (OSError, ValueError):
        return {}


def _splash_url():
    url = os.environ.get("LOCAL_AI_SPLASH_URL") or _settings().get("splash_url")
    if url:
        return str(url).rstrip("/")

    # Fall back to the host/port in the active Splash start script.
    try:
        import re
        script = (CONFIG_DIR / "start-splash.sh").read_text()
        host = re.search(r"--host[ =]+([0-9A-Za-z_.:-]+)", script)
        port = re.search(r"--port[ =]+([0-9]+)", script)
        if host or port:
            h = host.group(1) if host else "127.0.0.1"
            if h in ("0.0.0.0", "::"):
                h = "127.0.0.1"
            return f"http://{h}:{port.group(1) if port else 8000}"
    except OSError:
        pass

    return "http://127.0.0.1:8000"


SPLASH_URL = _splash_url()

HOST = "127.0.0.1"
PORT = 8090
TELEMETRY_INTERVAL = 2.0
