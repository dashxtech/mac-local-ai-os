"""Pick up code changes by itself when running as the background service.

When files of the app change (an update, or Claude committing a change on
this Mac), the service waits until nothing has changed for a few seconds,
rebuilds the user interface if its sources changed, and restarts the backend
if Python code changed. The restart waits (up to MAX_WAIT) while an answer is
being written or a node loads a model. Open pages notice the new build and
offer a reload (UpdateNotice.tsx).

Off with LOCAL_AI_AUTO_RELOAD=0. Only active in the background service.
"""
import asyncio
import logging
import os
import shutil
import subprocess
import time
from pathlib import Path

from app.core.config import BASE_DIR

log = logging.getLogger("autoreload")
BACKEND = BASE_DIR / "backend" / "app"
FRONTEND = BASE_DIR / "frontend"
INTERVAL = 10       # seconds between checks
SETTLE = 8          # wait until no file changed for this long
MAX_WAIT = 20 * 60  # an answer or a model load holds a restart up at most this long
STATE = {"last_reload": None, "last_build": None, "last_error": None, "pending": None}


def _newest(paths, suffixes):
    newest = 0.0
    for root in paths:
        if root.is_file():
            try:
                newest = max(newest, root.stat().st_mtime)
            except OSError:
                pass
            continue
        if not root.is_dir():
            continue
        for dirpath, dirnames, filenames in os.walk(root):
            dirnames[:] = [d for d in dirnames if d not in ("__pycache__", "node_modules", "dist", ".venv")]
            for f in filenames:
                if f.endswith(suffixes):
                    try:
                        newest = max(newest, os.stat(os.path.join(dirpath, f)).st_mtime)
                    except OSError:
                        pass
    return newest


def backend_stamp():
    return _newest([BACKEND], (".py",))


def frontend_stamp():
    return _newest([FRONTEND / "src", FRONTEND / "public", FRONTEND / "index.html",
                    FRONTEND / "package-lock.json", FRONTEND / "vite.config.ts"],
                   (".ts", ".tsx", ".css", ".html", ".json", ".svg", ".png"))


def built_stamp():
    try:
        return (FRONTEND / "dist" / "index.html").stat().st_mtime
    except OSError:
        return 0.0


def build_frontend():
    npm = shutil.which("npm")
    if not npm:
        from app.providers.cli import find_binary
        npm = find_binary("npm")
    if not npm:
        raise RuntimeError("npm not found, the UI cannot be rebuilt")
    env = dict(os.environ)
    env["PATH"] = os.path.dirname(npm) + os.pathsep + env.get("PATH", "")
    lock, marker = FRONTEND / "package-lock.json", FRONTEND / "node_modules" / ".package-lock.json"
    if not marker.exists() or (lock.exists() and lock.stat().st_mtime > marker.stat().st_mtime):
        subprocess.run([npm, "install", "--no-audit", "--no-fund", "--loglevel=error"], cwd=FRONTEND, env=env,
                       check=True, capture_output=True, text=True, timeout=900)
    r = subprocess.run([npm, "run", "build"], cwd=FRONTEND, env=env, capture_output=True, text=True, timeout=900)
    if r.returncode != 0:
        raise RuntimeError(((r.stderr or "") + (r.stdout or ""))[-800:])


def fix_script_modes():
    """Keep the command-line scripts runnable (an edit can drop the executable bit)."""
    scripts = BASE_DIR / "scripts"
    for f in [scripts / "laios", *scripts.glob("*.sh")]:
        try:
            mode = f.stat().st_mode
            if not mode & 0o100:
                f.chmod(mode | 0o755)
        except OSError:
            pass


def busy():
    """Somebody would lose an answer, a node would start loading a model from zero,
    a model is being downloaded, or an engine is being installed or updated."""
    from app.monitoring import node_memory
    from app.services import ai_gateway, engine_updates, model_hub
    return (ai_gateway.open_answers > 0 or ai_gateway.chat_active or node_memory.loading()
            or engine_updates.running() or model_hub.downloading())


def enabled():
    return os.environ.get("LOCAL_AI_SERVICE") == "1" and os.environ.get("LOCAL_AI_AUTO_RELOAD", "1") != "0"


async def watch():
    from app.services import lifecycle
    await asyncio.to_thread(fix_script_modes)
    start_backend = backend_stamp()
    seen_backend, seen_front = start_backend, frontend_stamp()
    failed_front = 0.0  # sources that failed to build: retry only after a new change
    while not lifecycle.STOPPING:
        await asyncio.sleep(INTERVAL)
        try:
            b, f = await asyncio.to_thread(backend_stamp), await asyncio.to_thread(frontend_stamp)
            if b != seen_backend or f != seen_front:
                seen_backend, seen_front = b, f
                STATE["pending"] = time.time()
                continue  # wait until the files stop changing
            if time.time() - max(b, f) < SETTLE:
                continue
            if f > built_stamp() and f != failed_front:
                log.info("UI sources changed: rebuilding")
                try:
                    await asyncio.to_thread(build_frontend)
                except Exception:
                    failed_front = f
                    raise
                STATE["last_build"] = time.time()
                STATE["last_error"] = None
            STATE["pending"] = None
            fix_script_modes()
            if b > start_backend and lifecycle.can_restart():
                if busy() and time.time() - b < MAX_WAIT:
                    continue
                log.info("Backend code changed: restarting")
                STATE["last_reload"] = time.time()
                from app.services import audit_log
                audit_log.record("system.auto_restart", {})
                lifecycle.request_restart()
                return
        except Exception as exc:  # noqa: BLE001 - never take the app down
            STATE["last_error"] = str(exc)[:800]
            log.warning("auto reload: %s", exc)
            STATE["pending"] = None
