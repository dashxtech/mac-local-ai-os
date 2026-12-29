"""Keeps the helper running while Mac control is on, and routes its events."""
import asyncio
import logging

from app.maccontrol import bar, bridge as b, control, recordings, settings as mac_settings
from app.maccontrol.bridge import HelperError, bridge

log = logging.getLogger("maccontrol")
RETRY = (2, 5, 15, 60)
problem = ""              # why the helper is not running (shown in Settings)
building = False
wake = asyncio.Event()


async def on_event(msg):
    kind = msg.get("event")
    if kind == "stop":
        await control.stop("you")
    elif kind == "recorded":
        await recordings.on_recorded(msg.get("step") or {})
    elif kind == "ask":
        await bar.on_ask(msg)
    elif kind == "audio":
        await bar.on_audio(msg)
    elif kind == "decide":
        bar.on_decide(msg)
    elif kind == "window_closed" and control.session:
        await control.stop("the closed window")


async def configure():
    s = mac_settings.load()
    await bridge.request("configure", bar=s["bar"], bar_key=s["bar_key"], stop_key=s["stop_key"])


async def install():
    """Build the helper (first time, or after an update the user asked for)."""
    global building, problem
    if building:
        return
    building = True
    problem = ""
    try:
        if bridge.connected:
            await quit_helper()
        await asyncio.to_thread(b.build)
    except (HelperError, OSError) as exc:
        problem = str(exc)
    except Exception as exc:  # noqa: BLE001
        log.exception("helper build failed")
        problem = f"Building the helper failed: {exc}"[:300]
    finally:
        building = False
        wake.set()


async def reveal():
    """Show the helper in Finder, so it can be added to a macOS permission list by hand."""
    if not b.installed():
        raise HelperError("The helper is not installed yet")
    try:
        proc = await asyncio.create_subprocess_exec(
            "/usr/bin/open", "-R", str(b.APP), stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.DEVNULL)
        code = await proc.wait()
    except OSError as exc:
        raise HelperError(f"Could not open Finder: {exc}")
    if code != 0:
        raise HelperError("Could not show the helper in Finder")


async def quit_helper():
    await control.stop("the restart of the helper")
    try:
        await bridge.request("quit", timeout=5)
    except HelperError:
        pass
    await bridge.close()


async def run_forever():
    """Idles while the feature is off."""
    global problem
    bridge.on_event = on_event
    tries = 0
    try:
        while True:
            wake.clear()
            on = mac_settings.load()["enabled"] and b.supported()
            if not on and bridge.connected:
                await quit_helper()
            if on and not building and not bridge.connected:
                if control.session is not None:
                    await control.stop("the lost helper")
                if not b.installed():
                    problem = problem or "The helper is not installed yet"
                else:
                    try:
                        try:
                            await bridge.connect()
                        except OSError:
                            await b.launch()
                            await asyncio.sleep(1.5)
                            await bridge.connect()
                        await configure()
                        problem, tries = "", 0
                    except (HelperError, OSError) as exc:
                        await bridge.close()
                        problem = f"The helper does not answer: {exc}"[:300]
                        tries += 1
            delay = 2 if bridge.connected or not on else RETRY[min(tries, len(RETRY) - 1)]
            try:
                await asyncio.wait_for(wake.wait(), delay)
            except asyncio.TimeoutError:
                pass
    finally:
        await bridge.close()


async def status():
    s = mac_settings.load()
    out = {"settings": s, "supported": b.supported(), "installed": b.installed(), "building": building,
           "running": bridge.connected, "problem": problem if s["enabled"] else "", "permissions": None,
           "outdated": b.installed() and b.outdated(), "app_path": str(b.APP),
           "bar_keys": mac_settings.BAR_KEYS, "stop_keys": mac_settings.STOP_KEYS}
    if bridge.connected:
        try:
            st = await bridge.request("status", timeout=5)
            out["permissions"] = {k: bool(st.get(k)) for k in ("accessibility", "screen", "microphone")}
            out["shortcut_problem"] = st.get("shortcut_problem") or ""
        except HelperError as exc:
            out["problem"] = str(exc)
    return out
