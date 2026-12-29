"""Start a local engine together with this app (switch on the engine's card).

When the app starts after login, the engine's own app is opened in the background,
unless something already answers on its port. Splash also has to start a model: it has
its own setting for that ("Start when Splash opens"), which the switch turns on, so the
last model picked in Splash comes back. A restart in place (update, settings) does not
open an engine you have quit.
"""
import asyncio
import json
import logging
import os
import plistlib

from app.core.config import DATA_DIR
from app.services import engine_install as ei

FILE = DATA_DIR / "engine-autostart.json"
RESTARTED = "LOCAL_AI_RESTARTED"      # set by app.serve when it restarts in place
DELAY = 5                             # let the login settle first
log = logging.getLogger(__name__)


def load():
    try:
        data = json.loads(FILE.read_text())
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def enabled(engine_id):
    """True or False, or None when the engine has no app that could be opened."""
    return bool(load().get(engine_id)) if ei.app_path(engine_id) else None


def _bundle_id(app):
    try:
        with open(app / "Contents/Info.plist", "rb") as f:
            return plistlib.load(f).get("CFBundleIdentifier")
    except (OSError, ValueError, plistlib.InvalidFileException):
        return None


async def save(engine_id, on):
    app = ei.app_path(engine_id)
    if on and app is None:
        raise ei.InstallError(f"{ei.ENGINES[engine_id]['name']} is not installed as an app")
    if on and engine_id == "splash":
        bundle = _bundle_id(app)
        code, text = await ei.run(["/usr/bin/defaults", "write", bundle, "startsLastModel", "-bool", "true"], 20) \
            if bundle else (1, "its settings were not found")
        if code != 0:
            raise ei.InstallError("Splash could not be set to start its last model: " + text.strip()[-160:])
    FILE.parent.mkdir(parents=True, exist_ok=True)
    FILE.write_text(json.dumps({**load(), engine_id: bool(on)}, indent=1))


async def start_all():
    """At the start of the app. Never raises."""
    if os.environ.get(RESTARTED):
        return []
    wanted = [e for e, on in load().items() if on and e in ei.ENGINES]
    if not wanted:
        return []
    await asyncio.sleep(DELAY)
    opened = []
    for engine_id in wanted:
        try:
            app = ei.app_path(engine_id)
            if app is None or await ei.port_open(ei.ENGINES[engine_id]["port"], 1):
                continue
            for _ in range(3):
                code, text = await ei.run(["/usr/bin/open", "-g", str(app)], 60)
                if code == 0:
                    opened.append(engine_id)
                    break
                await asyncio.sleep(DELAY)
            else:
                log.warning("%s did not open: %s", engine_id, text.strip()[-200:])
        except Exception:  # noqa: BLE001
            log.exception("could not start %s", engine_id)
    return opened
