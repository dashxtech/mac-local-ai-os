"""Newer versions of the programs installed with uv (`uv tool install`), such as
Open WebUI and the Hugging Face command (hf).

The list is what uv has on this Mac. The newest version comes from PyPI (only
the package name is asked for) and `uv tool upgrade` installs it. A program
that runs as a background service is restarted, but only while no answer is
being written. Open WebUI changes its database when a new version starts, which
cannot be undone, so its database is copied first.
"""
import asyncio
import os
import re
import sqlite3
import time
import tomllib
from pathlib import Path

import httpx
import psutil
from fastapi import APIRouter, Depends, HTTPException, Request

from app.services import engine_install as ei, engine_updates as eu
from app.services.engine_install import InstallError

NAMES = {"open-webui": "Open WebUI", "huggingface-hub": "Hugging Face command (hf)"}
NAME_RE = re.compile(r"^[a-z0-9][a-z0-9._-]{0,80}$")
WAIT_READY = 6 * 60


def tools_dir():
    own = os.environ.get("UV_TOOL_DIR")
    data = os.environ.get("XDG_DATA_HOME")
    return Path(own) if own else (Path(data) if data else ei.HOME / ".local/share") / "uv/tools"


def key(name):
    return "uv:" + name


def label(name):
    return NAMES.get(name, name)


def tool(name):
    """{name, installed, pinned} or None."""
    folder = tools_dir() / name
    if not NAME_RE.match(name) or not (folder / "uv-receipt.toml").is_file():
        return None
    info = re.sub(r"[-_.]+", "_", name)
    version = next((d.name[:-len(".dist-info")].split("-", 1)[1]
                    for d in folder.glob("lib/python*/site-packages/*.dist-info")
                    if re.sub(r"[-_.]+", "_", d.name.split("-", 1)[0]).lower() == info and "-" in d.name[:-10]), None)
    pinned = None
    try:
        reqs = tomllib.loads((folder / "uv-receipt.toml").read_text())["tool"]["requirements"]
        pinned = next((r.get("specifier") for r in reqs if isinstance(r, dict) and r.get("name") == name), None)
    except (OSError, ValueError, KeyError, TypeError):
        pass
    return {"name": name, "installed": version, "pinned": pinned if "=" in (pinned or "") and ">" not in pinned else None}


def tools():
    try:
        found = [tool(d.name) for d in sorted(tools_dir().iterdir()) if d.is_dir()]
    except OSError:
        return []
    return sorted((t for t in found if t), key=lambda t: (t["name"] not in NAMES, t["name"]))


def view(t):
    s = eu.saved(key(t["name"]))
    return {**t, "label": label(t["name"]), "latest": s.get("latest"), "checked_at": s.get("checked_at"),
            "available": eu.newer(s.get("latest"), t["installed"]), "error": s.get("error"),
            "job": ei.public_job(ei.JOBS.get(key(t["name"])))}


def listing():
    return [view(t) for t in tools()]


async def check(name):
    t = await asyncio.to_thread(tool, name)
    if t is None:
        return None
    try:
        latest = (await eu._fetch(f"https://pypi.org/pypi/{name}/json")).json()["info"]["version"]
        eu.save(key(name), latest=eu.clean(latest), checked_at=time.time(), tried_at=time.time(), error=None)
    except (InstallError, KeyError, TypeError, ValueError) as exc:
        eu.save(key(name), tried_at=time.time(),
                error=str(exc) if isinstance(exc, InstallError) else "PyPI has no version for it")
    return view(t)


def service(name):
    """The loaded launchd service that runs this program, or None."""
    from app.monitoring import services
    plain = re.sub(r"[^a-z0-9]", "", name)
    for svc in services.discover().values():
        if plain in re.sub(r"[^a-z0-9]", "", svc["label"].lower()) \
                and services.launchd_state(svc)["state"] not in ("not loaded", "unknown"):
            return svc
    return None


def running(name):
    """Processes started from this tool's own environment."""
    inside = str(tools_dir() / name) + "/"
    out = []
    for p in psutil.process_iter(["cmdline", "exe"]):
        words = [p.info.get("exe") or "", *(p.info.get("cmdline") or [])[:2]]
        if any(w.startswith(inside) for w in words):
            out.append(p)
    return out


def webui_database(procs):
    """Open WebUI's webui.db: DATA_DIR of the running program, else inside the package."""
    places = []
    for p in procs:
        try:
            if p.environ().get("DATA_DIR"):
                places.append(Path(p.environ()["DATA_DIR"]))
        except (psutil.Error, OSError):
            pass
    places += (tools_dir() / "open-webui").glob("lib/python*/site-packages/open_webui/data")
    return next((d / "webui.db" for d in places if (d / "webui.db").is_file()), None)


def copy_database(db, version):
    """A consistent copy next to the original, also while the program runs."""
    dest = db.with_name(f"webui.db.before-update-from-{version}")
    tmp = dest.with_name(dest.name + ".tmp")
    tmp.unlink(missing_ok=True)
    src = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
    out = sqlite3.connect(tmp)
    try:
        src.backup(out)
    finally:
        out.close()
        src.close()
    os.chmod(tmp, 0o600)
    tmp.replace(dest)
    return dest


async def _update(name, job):
    from app.monitoring import services
    from app.services.voice import _uv
    job["step"] = "Looking up the newest version"
    v = await check(name)
    if v is None:
        raise InstallError("uv does not have this program any more")
    if v["error"]:
        raise InstallError("Could not look up the newest version: " + v["error"])
    if not v["available"]:
        job["note"] = f"Version {v['installed']} is already the newest."
        return
    uv = _uv()
    if not uv:
        raise InstallError("uv was not found on this Mac")
    job["version"] = v["latest"]
    async with eu.Quiet(key(name), job, label(name)):
        procs = await asyncio.to_thread(running, name)
        svc = await asyncio.to_thread(service, name) if procs else None
        copy = None
        if name == "open-webui":
            job["step"] = "Copying Open WebUI's database"
            db = await asyncio.to_thread(webui_database, procs)
            if db is None:
                raise InstallError("Open WebUI's database was not found, so no copy could be made and nothing was "
                                   "updated. Start Open WebUI and try again.")
            try:
                copy = await asyncio.to_thread(copy_database, db, v["installed"])
            except (OSError, sqlite3.Error) as exc:
                raise InstallError(f"Open WebUI's database could not be copied, so nothing was updated: {exc}") from None
        job["step"] = f"Downloading and installing {label(name)} {v['latest']}"
        code, text = await ei.run([str(uv), "tool", "upgrade", name], 3600)
        now = await asyncio.to_thread(tool, name)
        if code != 0 or not now or not eu.newer(now["installed"], v["installed"]):
            raise InstallError("uv did not install a newer version: " + text.strip()[-240:])
        kept = f" A copy of its database is in {copy}." if copy else ""
        if not procs:
            job["note"] = f"Updated to {now['installed']}." + kept
            return
        if svc is None:
            job["note"] = f"Updated. Restart {label(name)} where you started it to use the new version." + kept
            return
        job["step"] = f"Restarting {label(name)}"
        try:
            await asyncio.to_thread(services.control, svc, "restart")
        except (PermissionError, RuntimeError) as exc:
            raise InstallError(f"{label(name)} was updated but could not be restarted: {exc}") from None
        if svc.get("health_url") and not await _healthy(svc):
            raise InstallError(f"{label(name)} was updated but does not answer yet. Look at Services for its log." + kept)
        job["note"] = f"Updated to {now['installed']} and restarted." + kept


async def _healthy(svc):
    from app.monitoring import services
    await asyncio.sleep(eu.POLL)        # the old process needs a moment to go away
    end = time.monotonic() + WAIT_READY
    async with httpx.AsyncClient(timeout=4, trust_env=False) as c:
        while time.monotonic() < end:
            r = await services.health.check(svc, c)
            if r and r["ok"]:
                return True
            await asyncio.sleep(eu.POLL)
    return False


router = APIRouter(prefix="/api/v1/uv-tools", tags=["engines"], dependencies=[Depends(ei._authorize)])


@router.post("/{name}/update", status_code=202)
async def post_update(name: str, request: Request):
    ei._admin(request)
    t = tool(name)
    if t is None:
        raise HTTPException(404, "uv has no such program on this Mac")
    if t["pinned"]:
        raise HTTPException(409, f"It was installed with a fixed version ({t['pinned']})")
    return ei.public_job(ei.start(key(name), "update", lambda job: _update(name, job)))
