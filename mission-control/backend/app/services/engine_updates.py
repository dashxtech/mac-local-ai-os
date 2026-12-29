"""Newer versions of the local engines: check, update, restart, go back.

An engine can be on this Mac in different ways, and each has its own update:
- Homebrew (Splash, Ollama, oMLX): `brew upgrade`; the old version stays on
  disk, so you can go back to it.
- an app in Applications: the maker's download, checked like a new install
  (signature, notarization, same maker), the old app is put back when the new
  one does not start.
- LM Studio's background server: `lms daemon update`.

The version compared with is the one that way of installing really offers (the
Homebrew formula, not GitHub, for a Homebrew install). Only the version number
is read from the maker's site; nothing about you is sent.

An engine is restarted only while it does nothing. It is never killed in the
middle of an answer: after WAIT_IDLE the update stops with a Restart button.
"""
import asyncio
import json
import logging
import os
import plistlib
import re
import shutil
import time
from pathlib import Path

import httpx
import psutil
from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field

from app.core.config import DATA_DIR
from app.services import engine_install as ei
from app.services.engine_install import InstallError

log = logging.getLogger("engine_updates")
FILE = DATA_DIR / "engine-updates.json"
REFRESH = 6 * 3600        # between checks for new versions
RETRY = 3600              # after a check that failed
WAIT_IDLE = 15 * 60       # an answer holds a restart up at most this long
WAIT_READY = 8 * 60       # the first start of a new version prepares the model again
POLL = 3
BUSY_CPU = 15.0           # percent; engines without a request counter
BREW_DIRS = [Path("/opt/homebrew"), Path("/usr/local")]

GITHUB = {"splash": "incoai/splash", "omlx": "jundot/omlx", "ollama": "ollama/ollama"}
FORMULA = {"splash": "https://raw.githubusercontent.com/incoai/homebrew-tap/HEAD/Formula/splash.rb",
           "omlx": "https://raw.githubusercontent.com/jundot/omlx/main/Formula/omlx.rb"}
OLLAMA_FORMULA = "https://formulae.brew.sh/api/formula/ollama.json"
LMSTUDIO_APP = "https://versions-prod.lmstudio.ai/update/darwin/arm64/"
LMSTUDIO_DMG = "https://installers.lmstudio.ai/darwin/arm64/{v}/LM-Studio-{v}-arm64.dmg"
APPS = {"ollama": "Ollama.app", "omlx": "oMLX.app", "splash": "Splash.app", "lmstudio": "LM Studio.app"}
LABELS = {"brew": "Homebrew", "app": "app", "headless": "background server"}
_scan = {"at": 0.0, "procs": {}}


# ---- versions ------------------------------------------------------------------------

def parse(text):
    """Comparable: (numbers, build). 'v1.9.1', '0.4.32+3', '0.0.25-1', '1.8.0_1' all work."""
    text = str(text or "").strip()
    nums = [int(x) for x in re.findall(r"\d+", re.split(r"(?i)-?(?:rc|beta|alpha|dev)", text)[0])]
    main = tuple((nums + [0, 0, 0])[:3])
    return main, (nums[3] if len(nums) > 3 else None), not re.search(r"(?i)rc|beta|alpha|dev", text)


def newer(a, b):
    """True when version a is newer than b."""
    if not a or not b:
        return False
    (ma, ba, fa), (mb, bb, fb) = parse(a), parse(b)
    if ma != mb:
        return ma > mb
    if fa != fb:
        return fa               # 1.0.0 is newer than 1.0.0rc1
    return ba is not None and bb is not None and ba > bb


def clean(text):
    return str(text).strip().removeprefix("v") if text else None


def app_version(app):
    try:
        with open(Path(app) / "Contents/Info.plist", "rb") as f:
            return clean(plistlib.load(f).get("CFBundleShortVersionString"))
    except (OSError, ValueError, plistlib.InvalidFileException):
        return None


# ---- what is installed ------------------------------------------------------------------

def brew_prefix():
    return next((p for p in BREW_DIRS if (p / "bin/brew").exists()), None)


def brew_info(engine_id):
    """{version, others, linked_at} of a Homebrew install, or None."""
    prefix = brew_prefix()
    if prefix is None or engine_id not in GITHUB:
        return None
    opt, rack = prefix / "opt" / engine_id, prefix / "Cellar" / engine_id
    try:
        keg = opt.resolve(strict=True)
        if keg.parent != rack.resolve():
            return None
        others = [k.name for k in rack.iterdir()
                  if k.is_dir() and k.name != keg.name and not k.name.startswith(".") and (k / "bin").is_dir()]
        return {"version": keg.name, "path": str(keg), "linked_at": opt.lstat().st_mtime,
                "others": sorted(others, key=lambda v: parse(v)[:1], reverse=True)}
    except OSError:
        return None


def own_brew(engine_id, brew, app):
    """Homebrew may belong to another account of this Mac: a copy this account cannot run
    does not count, and next to an app of its own neither does one it cannot update."""
    if not ei.usable(Path(brew["path"]) / "bin" / engine_id):
        return False
    return not app or os.access(brew_prefix() / "Cellar", os.W_OK)


def find_app(engine_id):
    return next((d / APPS[engine_id] for d in ei.app_dirs() if (d / APPS[engine_id]).is_dir()), None)


def processes(engine_id, fresh=False):
    """Running processes of an engine: [(psutil.Process, "app"|"brew"|"headless")]."""
    if fresh or time.time() - _scan["at"] > 10:
        found = {e: [] for e in ei.ENGINES}
        for p in psutil.process_iter(["exe", "cmdline"]):
            words = [p.info.get("exe") or "", *(p.info.get("cmdline") or [])[:4]]
            for e in found:
                kind = _kind_of(e, words)
                if kind:
                    found[e].append((p, kind))
                    break
        _scan.update(at=time.time(), procs=found)
    return _scan["procs"].get(engine_id, [])


def _kind_of(engine_id, words):
    for w in words:
        if f"/{APPS[engine_id]}/" in w:
            return "app"
        if engine_id == "lmstudio":
            if "/.lmstudio/llmster" in w:
                return "headless"
        elif w.startswith("/") and (f"/Cellar/{engine_id}/" in w or f"/opt/{engine_id}/" in w):
            return "brew"
    return None


def install_kind(engine_id):
    """How the copy in use was installed: the running one first."""
    here = {}
    brew, app = brew_info(engine_id), find_app(engine_id)
    if brew and not own_brew(engine_id, brew, app):
        brew = None
    if brew:
        here["brew"] = brew
    if app:
        here["app"] = {"version": app_version(app), "path": str(app), "others": []}
    if engine_id == "lmstudio" and ei.lms_path() and not app:
        here["headless"] = {"version": saved(engine_id).get("installed"), "path": str(ei.lms_path()), "others": []}
    if not here:
        return None, None
    running = {k for _, k in processes(engine_id)}
    kind = next((k for k in ("brew", "app", "headless") if k in here and k in running), None) or next(iter(here))
    return kind, here[kind]


# ---- the newest version --------------------------------------------------------------------

def load():
    try:
        data = json.loads(FILE.read_text())
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def saved(engine_id):
    e = load().get(engine_id)
    return e if isinstance(e, dict) else {}


def save(engine_id, **values):
    data = load()
    data[engine_id] = {**(data.get(engine_id) if isinstance(data.get(engine_id), dict) else {}), **values}
    FILE.parent.mkdir(parents=True, exist_ok=True)
    tmp = FILE.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, indent=1))
    tmp.replace(FILE)


async def _fetch(url):
    try:
        async with ei.client(20.0) as c:
            r = await c.get(url)
    except httpx.HTTPError as exc:
        raise InstallError(f"{url.split('/')[2]} did not answer ({type(exc).__name__})") from None
    if r.status_code not in (200, 204):
        raise InstallError(f"{url.split('/')[2]} answered {r.status_code}")
    return r


async def latest_version(engine_id, kind, installed):
    try:
        if engine_id == "lmstudio" and kind == "app":
            r = await _fetch(LMSTUDIO_APP + ".".join(map(str, parse(installed)[0])))
            if r.status_code == 204:        # nothing newer
                return installed
            d = r.json()
            found = f"{d['version']}+{d['build']}" if d.get("build") else d["version"]
        elif engine_id == "lmstudio":
            text = (await _fetch(ei.ENGINES["lmstudio"]["script"])).text
            found = re.search(r'^\s*APP_VERSION="?([\w.+-]+)', text, re.M).group(1).replace("-", "+")
        elif kind == "brew" and engine_id == "ollama":
            found = (await _fetch(OLLAMA_FORMULA)).json()["versions"]["stable"]
        elif kind == "brew":
            url = re.search(r'^\s*url "([^"]+)"', (await _fetch(FORMULA[engine_id])).text, re.M).group(1)
            found = re.search(r"\d+\.\d+(?:\.\d+)*", url).group(0)
        else:
            found = (await _fetch(f"https://api.github.com/repos/{GITHUB[engine_id]}/releases/latest")).json()["tag_name"]
    except (AttributeError, KeyError, TypeError, ValueError):
        raise InstallError("The maker's page has no version number we can read") from None
    if not re.search(r"\d", str(found)):
        raise InstallError("The maker's page has no version number we can read")
    return clean(found)


async def headless_version():
    """llmster's version; None when its background server is not running."""
    lms = ei.lms_path()
    if lms is None:
        return None
    code, text = await ei.run([str(lms), "daemon", "status"], 30)
    m = re.search(r"llmster v?(\d[\w.+-]*)", text)
    return m.group(1) if code == 0 and m else None


async def check(engine_id):
    kind, inst = await asyncio.to_thread(install_kind, engine_id)
    if kind is None:
        return None
    if kind == "headless":
        v = await headless_version()
        if v:
            inst["version"] = v
            save(engine_id, installed=v)
    try:
        latest = await latest_version(engine_id, kind, inst["version"])
        save(engine_id, latest=latest, kind=kind, checked_at=time.time(), tried_at=time.time(), error=None)
    except InstallError as exc:
        save(engine_id, tried_at=time.time(), error=str(exc)[:200])
    return view(engine_id)


def view(engine_id):
    """What the engine card shows about versions, or None when nothing is known to be installed."""
    kind, inst = install_kind(engine_id)
    if kind is None:
        return None
    s = saved(engine_id)
    latest = s.get("latest") if s.get("kind") == kind else None
    out = {"kind": kind, "kind_label": LABELS[kind], "installed": inst["version"], "latest": latest,
           "available": newer(latest, inst["version"]), "checked_at": s.get("checked_at") if latest else None,
           "error": s.get("error"), "previous": None, "restart_needed": False}
    if kind == "brew":
        older = [v for v in inst["others"] if newer(inst["version"], v)]
        out["previous"] = older[0] if older else None
        started = [_started(p) for p, k in processes(engine_id) if k == "brew"]
        out["restart_needed"] = bool(started) and min(started) < inst["linked_at"] - 1
    return out


def _started(proc):
    try:
        return proc.create_time()
    except psutil.Error:
        return time.time()


# ---- is it doing something? --------------------------------------------------------------------

async def splash_state():
    from app.core.config import SPLASH_URL
    from app.services import model_manager
    s = await model_manager.runtime_status()
    if s.get("reachable"):
        return s
    try:
        async with httpx.AsyncClient(timeout=5, trust_env=False, transport=ei.TRANSPORT) as c:
            d = (await c.get(SPLASH_URL + "/status")).raise_for_status().json()
        return {"reachable": True, "ready": d.get("ready"), "pid": (d.get("instance") or {}).get("pid"),
                "active_requests": len(d.get("active_requests") or [])}
    except (httpx.HTTPError, ValueError, AttributeError):
        return {"reachable": False}


async def _cpu(engine_id):
    procs = [p for p, _ in processes(engine_id, fresh=True)]

    def total(first):
        out = 0.0
        for p in procs:
            try:
                out += p.cpu_percent(None)
            except psutil.Error:
                pass
        return 0.0 if first else out
    total(True)
    await asyncio.sleep(1)
    return total(False)


async def busy(engine_id):
    """Would somebody lose an answer or a download? (reason or None)"""
    from app.services import ai_gateway, engines
    if ai_gateway.open_answers > 0 or ai_gateway.chat_active:
        return "an answer is being written"
    if engine_id == "ollama" and any(j.get("status") == "running" for j in engines.jobs.values()):
        return "a model is being downloaded"
    if engine_id == "splash" or engine_id.startswith("uv:"):      # a uv program may be chatting through Splash
        s = await splash_state()
        if s.get("reachable") or engine_id != "splash":
            return "it is answering a request" if s.get("active_requests") else None
    if engine_id == "omlx":
        try:
            async with httpx.AsyncClient(timeout=3, trust_env=False, transport=ei.TRANSPORT) as c:
                r = await c.get("http://127.0.0.1:8000/api/status")
            if r.status_code == 200 and "active_requests" in r.json():
                d = r.json()
                return "it is answering a request" if d["active_requests"] or d.get("waiting_requests") \
                    or d.get("models_loading") else None
        except (httpx.HTTPError, ValueError, TypeError):
            pass
    return "it is working on something" if await _cpu(engine_id) > BUSY_CPU else None


class Quiet:
    """Waits until the engine is idle. For Splash it also keeps new chats of this
    app out (they get "busy") until the restart is over."""

    def __init__(self, engine_id, job, name=None):
        self.id, self.job, self.held = engine_id, job, False
        self.name = name or ei.ENGINES[engine_id]["name"]

    async def __aenter__(self):
        from app.services import model_manager, model_operations
        lock = model_operations.operation_lock
        name = self.name
        end = time.monotonic() + WAIT_IDLE
        while True:
            why = "a model operation is running" if self.id == "splash" and (
                lock.locked() or model_manager.inventory()["operation_locked"]) else await busy(self.id)
            if why is None and self.id == "splash":
                if not lock.locked():
                    await lock.acquire()
                    self.held = True
                    try:
                        why = await busy(self.id)     # nothing came in between
                    except BaseException:
                        self._release()
                        raise
                    if why is not None:
                        self._release()
                else:
                    why = "a model operation is running"
            if why is None:
                return self
            if time.monotonic() > end:
                raise InstallError(f"{name} was busy the whole time ({why}), so it was not restarted. Try again later.")
            self.job["step"] = f"Waiting for {name}: {why}"
            await asyncio.sleep(POLL)

    def _release(self):
        from app.services import model_operations
        if self.held:
            self.held = False
            model_operations.operation_lock.release()

    async def __aexit__(self, *exc):
        self._release()


# ---- restart ---------------------------------------------------------------------------------------

def launchd_service(engine_id):
    """The loaded launchd service (not brew's own) that runs an engine, or None."""
    from app.monitoring import services
    for svc in services.discover().values():
        if engine_id in svc["label"].lower() and not svc["label"].startswith("homebrew."):
            if services.launchd_state(svc)["state"] not in ("not loaded", "unknown"):
                return svc
    return None


def brew_env():
    prefix = brew_prefix()
    return {**os.environ, "PATH": f"{prefix}/bin:{prefix}/sbin:/usr/bin:/bin:/usr/sbin:/sbin",
            "HOMEBREW_NO_AUTO_UPDATE": "1", "HOMEBREW_NO_INSTALL_CLEANUP": "1", "HOMEBREW_NO_ASK": "1",
            "HOMEBREW_NO_INSTALLED_DEPENDENTS_CHECK": "1", "HOMEBREW_NO_ENV_HINTS": "1", "NONINTERACTIVE": "1"}


async def brew(*args, timeout=600):
    prefix = brew_prefix()
    if prefix is None:
        raise InstallError("Homebrew was not found")
    return await ei.run([str(prefix / "bin/brew"), *args], timeout, env=brew_env())


async def answers(engine_id, before_pid=None, seconds=None):
    """Waits until the engine serves again (Splash: a new process that is ready)."""
    if engine_id != "splash":
        return await ei.port_open(ei.ENGINES[engine_id]["port"], seconds or 90)
    end = time.monotonic() + (seconds or WAIT_READY)
    while time.monotonic() < end:
        s = await splash_state()
        if s.get("ready") and s.get("pid") != before_pid:
            return True
        await asyncio.sleep(POLL)
    return False


async def restart_brew(engine_id, job):
    """Restarts a Homebrew engine the way it was started. Call inside Quiet."""
    from app.monitoring import services
    name = ei.ENGINES[engine_id]["name"]
    procs = await asyncio.to_thread(processes, engine_id, True)
    if not any(k == "brew" for _, k in procs):
        job["note"] = f"{name} is not running now. The new version is used at its next start."
        return
    pid = (await splash_state()).get("pid") if engine_id == "splash" else None
    job.update(step=f"Restarting {name} and loading its model", progress=None, detail=None)
    svc = await asyncio.to_thread(launchd_service, engine_id)
    plist = Path.home() / "Library/LaunchAgents" / f"homebrew.mxcl.{engine_id}.plist"
    if svc:
        try:
            await asyncio.to_thread(services.control, svc, "restart")
        except (PermissionError, RuntimeError) as exc:
            raise InstallError(f"The new files are in place, but {name} could not be restarted: {exc}") from None
    elif plist.exists():
        code, text = await brew("services", "restart", engine_id, timeout=120)
        if code != 0:
            raise InstallError(f"The new files are in place, but {name} could not be restarted: " + text.strip()[-160:])
    else:
        job["note"] = f"{name} was started by hand, so restart it where you started it to use this version."
        return
    if not await answers(engine_id, pid):
        raise InstallError(f"{name} did not become ready after the restart. Look at Services for its log, "
                           "or go back to the previous version.")


async def quit_app(app, engine_id):
    """Asks every process of an app bundle to end. True when it was running."""
    inside = str(app) + "/"

    def mine():
        out = []
        for p, kind in processes(engine_id, fresh=True):
            try:
                if kind == "app" and p.exe().startswith(inside):
                    out.append(p)
            except psutil.Error:
                pass
        return out
    procs = await asyncio.to_thread(mine)
    if not procs:
        return False
    for p in procs:
        try:
            p.terminate()
        except psutil.Error:
            pass
    for _ in range(30):
        await asyncio.sleep(1)
        if not await asyncio.to_thread(mine):
            return True
    raise InstallError(f"{APPS[engine_id].removesuffix('.app')} did not quit. Quit it yourself, then try again.")


# ---- updates -----------------------------------------------------------------------------------------

async def _brew_update(engine_id, job, inst):
    name = ei.ENGINES[engine_id]["name"]
    job["step"] = "Asking Homebrew for the newest version"
    code, text = await brew("update", "--quiet")
    if code != 0:
        raise InstallError("Homebrew could not refresh its list: " + text.strip()[-200:])
    target = saved(engine_id).get("latest")
    have = next((v for v in inst["others"] if newer(v, inst["version"]) and not newer(target, v)), None)

    async def put_in_place():
        if have:                # you went back earlier: the newer version is still on disk
            return await _link(engine_id, have, job)
        job["step"] = f"Installing {name} {target or ''}".strip()
        code, text = await brew("upgrade", "--formula", engine_id, timeout=3600)
        now = brew_info(engine_id)
        if not now or not newer(now["version"], inst["version"]):
            raise InstallError(f"Homebrew did not install a newer {name}: " + text.strip()[-240:])

    if not have:
        job["step"] = f"Downloading {name} {target or ''}".strip()
        code, text = await brew("fetch", "--formula", engine_id, timeout=3600)
        if code != 0:
            raise InstallError(f"Homebrew could not download {name}: " + text.strip()[-240:])
    if engine_id == "splash":   # its files are read while it runs, so they change only while it is idle
        async with Quiet(engine_id, job):
            await put_in_place()
            await restart_brew(engine_id, job)
    else:                       # may be built from source for minutes: do not wait with that
        await put_in_place()
        async with Quiet(engine_id, job):
            await restart_brew(engine_id, job)


LINK_DIRS = ("bin", "sbin", "etc", "include", "lib", "share", "Frameworks", "var/homebrew/linked")


def switch_links(engine_id, version):
    """Points Homebrew's links of an engine at another version in the Cellar.

    `brew link` cannot do this: it always takes the newest version, also right
    after another one was chosen. The links are changed one by one, each in one
    step, so the command never goes missing.
    """
    prefix = brew_prefix()
    rack = prefix / "Cellar" / engine_id
    ours = re.compile(rf"(^|/)Cellar/{re.escape(engine_id)}/[^/]+(?=/|$)")

    def point(link, to):
        tmp = link.with_name(f".{link.name}-laios")
        tmp.unlink(missing_ok=True)
        tmp.symlink_to(to)
        tmp.replace(link)
    for top in LINK_DIRS:
        for folder, dirs, files in os.walk(prefix / top):
            for name in dirs + files:
                link = Path(folder) / name
                if not link.is_symlink():
                    continue
                old = os.readlink(link)
                new = ours.sub(lambda m: f"{m.group(1)}Cellar/{engine_id}/{version}", old, count=1)
                if new != old and (link.parent / new).exists():
                    point(link, new)
    for tool in (rack / version / "bin").iterdir():     # commands the other version did not have
        link = prefix / "bin" / tool.name
        if not link.exists() and not link.is_symlink():
            point(link, f"../Cellar/{engine_id}/{version}/bin/{tool.name}")
    point(prefix / "opt" / engine_id, f"../Cellar/{engine_id}/{version}")


async def _link(engine_id, version, job):
    """Makes another installed version the one in use, and makes sure that it is."""
    if not (brew_prefix() / "Cellar" / engine_id / version / "bin").is_dir():
        raise InstallError(f"Version {version} is no longer on this Mac")
    before = brew_info(engine_id)["version"]
    job["step"] = f"Switching to version {version}"
    try:
        await asyncio.to_thread(switch_links, engine_id, version)
    except OSError as exc:
        await asyncio.to_thread(switch_links, engine_id, before)
        raise InstallError(f"The version could not be switched: {exc}") from None
    _in_use(engine_id, version)


def _in_use(engine_id, version):
    now = (brew_info(engine_id) or {}).get("version")
    if now != version:
        raise InstallError(f"Version {version} was chosen, but {now or 'none'} is in use")


async def _team(app):
    code, text = await ei.run(["/usr/bin/codesign", "-dv", str(app)], 60)
    m = re.search(r"TeamIdentifier=(\S+)", text)
    return m.group(1) if m else None


async def _app_update(engine_id, job, inst):
    name, old_app = ei.ENGINES[engine_id]["name"], Path(inst["path"])
    urls = None
    if engine_id == "lmstudio":
        urls = [LMSTUDIO_DMG.format(v=saved(engine_id)["latest"].replace("+", "-"))]
    folder = ei._temp()
    backup = old_app.with_name(old_app.stem + ".old-laios.app")
    try:
        new_app = await ei.fetch_app(engine_id, job, folder, urls, APPS[engine_id])
        if not newer(app_version(new_app), inst["version"]):
            raise InstallError(f"The download is {name} {app_version(new_app)}, not newer than yours")
        if await _team(new_app) != await _team(old_app):
            raise InstallError("The download is signed by a different maker, so it was not installed")
        async with Quiet(engine_id, job):
            served = await ei.port_open(ei.ENGINES[engine_id]["port"], 1)
            job.update(step=f"Replacing {name}", progress=None, detail=None)
            was_running = await quit_app(old_app, engine_id)
            try:
                if backup.exists():
                    shutil.rmtree(backup)
                old_app.rename(backup)
            except OSError:
                if was_running:
                    await ei.run(["/usr/bin/open", "-g", str(old_app)], 60)
                raise InstallError(f"macOS did not let this app replace {name}. Update it inside {name} itself, or allow "
                                   "Mac Local AI OS in System Settings > Privacy & Security > App Management.") from None
            try:
                code, text = await ei.run(["/usr/bin/ditto", str(new_app), str(old_app)], 600)
                if code != 0:
                    raise InstallError("Could not copy the new app: " + text.strip()[-200:])
                if was_running:
                    job["step"] = f"Starting {name}"
                    code, text = await ei.run(["/usr/bin/open", "-g", str(old_app)], 60)
                    if code != 0:
                        raise InstallError("The new app did not start: " + text.strip()[-200:])
            except BaseException:
                shutil.rmtree(old_app, ignore_errors=True)
                backup.rename(old_app)
                if was_running:
                    await ei.run(["/usr/bin/open", "-g", str(old_app)], 60)
                raise
            shutil.rmtree(backup, ignore_errors=True)
            if not was_running:
                return
            if engine_id == "splash":
                job["note"] = "Splash was updated and opened. Start your model again in its window."
            elif served:
                if engine_id == "lmstudio" and ei.lms_path():
                    await ei.run([str(ei.lms_path()), "server", "start"], 120)
                if not await answers(engine_id):
                    job["note"] = f"{name} was updated and opened, but its server does not answer yet. Look at its window."
    finally:
        shutil.rmtree(folder, ignore_errors=True)


async def _headless_update(engine_id, job, inst):
    lms = str(ei.lms_path())
    async with Quiet(engine_id, job):
        served = await ei.port_open(1234, 1)
        was_up = await headless_version() is not None
        job["step"] = "Updating LM Studio's background server"
        if was_up:
            await ei.run([lms, "daemon", "down"], 120)
        code, text = await ei.run([lms, "daemon", "update"], 1800)
        if was_up:
            job["step"] = "Starting LM Studio's server"
            await ei.run([lms, "daemon", "up"], 120)
            if served:
                await ei.run([lms, "server", "start"], 120)
        if code != 0:
            raise InstallError("LM Studio could not update itself: " + text.strip()[-200:])
        if served and not await answers(engine_id):
            job["note"] = "Updated, but the server does not answer yet. Start it with: lms server start"
        now = await headless_version()
        if now:
            save(engine_id, installed=now)


WORK = {"brew": _brew_update, "app": _app_update, "headless": _headless_update}


async def _update(engine_id, job):
    job["step"] = "Looking up the newest version"
    v = await check(engine_id)
    if v is None:
        raise InstallError("It is not installed in a way this app can update")
    if v["error"]:
        raise InstallError("Could not look up the newest version: " + v["error"])
    if not v["available"]:
        job["note"] = f"Version {v['installed']} is already the newest."
        return
    job["version"] = v["latest"]
    kind, inst = await asyncio.to_thread(install_kind, engine_id)
    if kind == "headless":
        inst["version"] = v["installed"]
    await WORK[kind](engine_id, job, inst)


async def _restart(engine_id, job):
    async with Quiet(engine_id, job):
        await restart_brew(engine_id, job)


async def _previous(engine_id, version, job):
    async with Quiet(engine_id, job):
        await _link(engine_id, version, job)
        await restart_brew(engine_id, job)
        _in_use(engine_id, version)
        job["note"] = job["note"] or f"{ei.ENGINES[engine_id]['name']} {version} is in use now."


def running():
    """An update, install or model download is going on (the app must not restart itself)."""
    return any(j["state"] == "running" for j in ei.JOBS.values())


# ---- in the background -------------------------------------------------------------------------------

def due(key):
    s = saved(key)
    return time.time() - (s.get("tried_at") or 0) >= (RETRY if s.get("error") else REFRESH)


async def announce(key, name, v, where="Connections > Local AI engines"):
    """One notification for each new version."""
    if v and v["available"] and not v.get("pinned") and saved(key).get("notified") != v["latest"]:
        from app.workflows import notify
        save(key, notified=v["latest"])
        have = f"You have {v['installed']}. " if v["installed"] else ""
        # models have checksums instead of version numbers
        title = f"{name}: a new version is available" if key.startswith(("model:", "ollama:")) \
            else f"{name} {v['latest']} is available"
        await asyncio.to_thread(notify.notify, title, f"{have}Update it in {where}.", "info", "engines")


async def check_due():
    from app.services import policies, updates, uv_tools
    if policies.load().local_only:       # nothing leaves this Mac by itself; the buttons still work
        return
    for engine_id in ei.ORDER:
        if due(engine_id):
            await announce(engine_id, ei.ENGINES[engine_id]["name"], await check(engine_id))
    for t in await asyncio.to_thread(uv_tools.tools):
        if due(uv_tools.key(t["name"])):
            v = await uv_tools.check(t["name"])
            if t["name"] in uv_tools.NAMES:      # other programs of yours are listed, not announced
                await announce(uv_tools.key(t["name"]), uv_tools.label(t["name"]), v)
    await updates.check_all(only_due=True)


async def loop():
    await asyncio.sleep(40)
    while True:
        try:
            await check_due()
        except Exception:  # noqa: BLE001
            log.exception("engine update check")
        await asyncio.sleep(600)


# ---- API ------------------------------------------------------------------------------------------------

router = APIRouter(prefix="/api/v1/engine-install", tags=["engines"], dependencies=[Depends(ei._authorize)])


def _installed(engine_id, request, only_brew=False):
    ei._admin(request)
    ei._known(engine_id)
    kind, inst = install_kind(engine_id)
    if kind is None:
        raise HTTPException(409, f"{ei.ENGINES[engine_id]['name']} is not installed in a way this app can update")
    if only_brew and kind != "brew":
        raise HTTPException(409, "Only for engines installed with Homebrew")
    return inst


@router.post("/check-updates")
async def post_check(request: Request):
    ei._admin(request)
    from app.services import uv_tools
    await asyncio.gather(*(check(e) for e in ei.ORDER), *(uv_tools.check(t["name"]) for t in uv_tools.tools()))
    return await ei.listing()


@router.post("/{engine_id}/update", status_code=202)
async def post_update(engine_id: str, request: Request):
    _installed(engine_id, request)
    ok, why = ei.supported(engine_id, ei.machine())
    if not ok:
        raise HTTPException(409, why)
    return ei.public_job(ei.start(engine_id, "update", lambda job: _update(engine_id, job)))


@router.post("/{engine_id}/restart", status_code=202)
async def post_restart(engine_id: str, request: Request):
    _installed(engine_id, request, only_brew=True)
    return ei.public_job(ei.start(engine_id, "restart", lambda job: _restart(engine_id, job)))


class PreviousBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    version: str = Field(pattern=r"^\d[\w.+-]{0,40}$")


@router.post("/{engine_id}/previous", status_code=202)
async def post_previous(engine_id: str, body: PreviousBody, request: Request):
    inst = _installed(engine_id, request, only_brew=True)
    if body.version not in inst["others"]:
        raise HTTPException(404, f"Version {body.version} is not on this Mac")
    return ei.public_job(ei.start(engine_id, "previous", lambda job: _previous(engine_id, body.version, job)))
