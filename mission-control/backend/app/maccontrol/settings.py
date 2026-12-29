"""Mac control settings (data/mac-control.json). Everything is off until the user turns it on."""
import json
import os

from app.core.config import DATA_DIR

FILE = DATA_DIR / "mac-control.json"
BAR_KEYS = {"ctrl+alt+space": "⌃⌥Space", "cmd+shift+space": "⌘⇧Space", "ctrl+alt+m": "⌃⌥M", "alt+space": "⌥Space"}
STOP_KEYS = {"ctrl+alt+escape": "⌃⌥Esc", "ctrl+alt+s": "⌃⌥S", "cmd+shift+escape": "⌘⇧Esc"}
DEFAULTS = {
    "enabled": False,            # the helper app runs and agents may use mac_control
    "remote": False,             # tasks started / approved over DashX private access or LAN
    "bar": True,                 # floating bar under a global shortcut
    "voice_commands": True,      # instant commands without a model (bar and Talk)
    "cloud_pictures": False,     # window pictures may go to a cloud model
    "bar_key": "ctrl+alt+space",
    "stop_key": "ctrl+alt+escape",
}


def load():
    try:
        raw = json.loads(FILE.read_text())
    except (OSError, ValueError):
        raw = {}
    raw = raw if isinstance(raw, dict) else {}
    out = dict(DEFAULTS)
    for k, default in DEFAULTS.items():
        if isinstance(default, bool) and isinstance(raw.get(k), bool):
            out[k] = raw[k]
    if raw.get("bar_key") in BAR_KEYS:
        out["bar_key"] = raw["bar_key"]
    if raw.get("stop_key") in STOP_KEYS:
        out["stop_key"] = raw["stop_key"]
    return out


def save(changes):
    data = {**load(), **{k: v for k, v in changes.items() if k in DEFAULTS and v is not None}}
    FILE.parent.mkdir(parents=True, exist_ok=True)
    tmp = FILE.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, indent=1))
    os.replace(tmp, FILE)
    return load()
