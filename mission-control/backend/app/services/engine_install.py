"""Install a local AI engine from the app (first-run setup and Connections).

Ollama, oMLX, Splash and LM Studio, each from its maker's own download, with
progress the window can show. Apps are copied to /Applications (or
~/Applications when that is not writable) only after macOS confirms the maker's
signature and Apple's notarization (codesign + Gatekeeper), so nothing needs
the administrator password. LM Studio uses its own documented headless
installer (llmster + the lms command in ~/.lmstudio).

A second step downloads a starter model that fits this Mac's memory:
Ollama through its API, LM Studio with `lms get`, oMLX through its admin API.
Splash picks models in its own app, so the app is opened for that.
Nothing is ever removed here.
"""
import asyncio
import contextlib
import json
import os
import platform
import re
import shutil
import tempfile
import time
from pathlib import Path

import httpx
from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field

from app.core.config import DATA_DIR

TRANSPORT = None      # tests swap in a mock transport
TMP_DIR = None        # tests: where downloads go (default: the system temp folder)
HOME = Path.home()

ENGINES = {
    "ollama": {
        "name": "Ollama", "port": 11434,
        "text": "Easiest start. Runs GGUF models and downloads them for you. Works on every Mac.",
        "url": "https://ollama.com", "license": "MIT", "app": "Ollama.app",
        "downloads": ["https://ollama.com/download/Ollama.dmg", "https://ollama.com/download/Ollama-darwin.zip"],
        "apple_silicon": False, "min_macos": "14.0", "min_chip": 1, "models": "auto"},
    "omlx": {
        "name": "oMLX", "port": 8000,
        "text": "Fast MLX server for Apple silicon, lives in the menu bar, with its own dashboard.",
        "url": "https://github.com/jundot/omlx", "license": "Apache-2.0", "app": "oMLX.app",
        "releases": "https://api.github.com/repos/jundot/omlx/releases/latest",
        "apple_silicon": True, "min_macos": "15.0", "min_chip": 1, "models": "auto"},
    "splash": {
        "name": "Splash", "port": 8000,
        "text": "Inference engine built for the newest Apple chips, with fast speculative decoding.",
        "url": "https://github.com/incoai/splash", "license": "Apache-2.0", "app": "Splash.app",
        "downloads": ["https://github.com/incoai/splash/releases/latest/download/Splash.dmg"],
        "apple_silicon": True, "min_macos": "26.4", "min_chip": 3, "models": "app"},
    "lmstudio": {
        "name": "LM Studio", "port": 1234,
        "text": "Runs both GGUF and MLX models. Installs its background server and the lms command.",
        "url": "https://lmstudio.ai", "license": "LM Studio terms (free)", "app": None,
        "script": "https://lmstudio.ai/install.sh",
        "apple_silicon": True, "min_macos": "14.0", "min_chip": 1, "models": "auto"},
}
ORDER = ["ollama", "omlx", "splash", "lmstudio"]

# Starter model per engine by unified memory (GB), leaving room for macOS and
# your apps. data/model-catalog.json can override this without a code change:
# either a list (Ollama, as before) or {"ollama": [...], "lmstudio": [...], ...}.
# Checked 2026-12-30 against the Ollama library, LM Studio, Hugging Face and Splash's own docs.
_QWEN4 = "newest Qwen, quick for its size, good for chat, knowledge and agents"
_QWEN4_8 = "newest Qwen in 8 bits: more exact than the 4-bit file, still quick"
_MUSE = "Meta's newest open model, very strong at agents and coding"
_GEMMA = "good all-rounder that also reads images and leaves room for your apps"
_QWEN35_9 = "quick and capable for its size, also reads images"
_QWEN35_4 = "small, keeps the Mac responsive, also reads images"
# "uncensored" is a second choice: a community version with the refusals removed, never the default.
CATALOG = {
    "ollama": [
        {"min_gb": 36, "model": "qwen4:35b-a3b", "size_gb": 37, "why": _QWEN4,
         "uncensored": {"model": "huihui_ai/Qwen4-abliterated:35b-a3b-UD-Q4_K_M", "size_gb": 36}},
        {"min_gb": 32, "model": "muse-glimmer-1.5:30b", "size_gb": 19, "why": _MUSE,
         "uncensored": {"model": "huihui_ai/qwen3.5-abliterated:27b", "size_gb": 17}},
        {"min_gb": 24, "model": "gemma4:12b", "size_gb": 8, "why": _GEMMA,
         "uncensored": {"model": "huihui_ai/qwen3.5-abliterated:9b", "size_gb": 6.6}},
        {"min_gb": 16, "model": "qwen3.5:9b", "size_gb": 6.6, "why": _QWEN35_9,
         "uncensored": {"model": "huihui_ai/qwen3.5-abliterated:9b", "size_gb": 6.6}},
        {"min_gb": 0, "model": "qwen3.5:4b", "size_gb": 3.3, "why": _QWEN35_4,
         "uncensored": {"model": "huihui_ai/qwen3.5-abliterated:4B", "size_gb": 3.3}},
    ],
    "lmstudio": [
        {"min_gb": 36, "model": "qwen/qwen4-35b-a3b", "size_gb": 21.5, "why": _QWEN4},
        {"min_gb": 24, "model": "google/gemma-4-12b", "size_gb": 7.5, "why": _GEMMA},
        {"min_gb": 16, "model": "qwen/qwen3.5-9b", "size_gb": 7, "why": _QWEN35_9},
        {"min_gb": 0, "model": "qwen/qwen3.5-4b", "size_gb": 3.8, "why": _QWEN35_4},
    ],
    "omlx": [
        {"min_gb": 96, "model": "mlx-community/Qwen4-35B-A3B-8bit", "size_gb": 60, "why": _QWEN4_8,
         "uncensored": {"model": "spellbreak/Qwen4-35B-A3B-uncensored-MLX-8bit", "size_gb": 60}},
        {"min_gb": 64, "model": "mlx-community/Qwen4-35B-A3B-4bit", "size_gb": 32, "why": _QWEN4,
         "uncensored": {"model": "mlx-community/Qwen4-35B-A3B-Heretic-V2-4bit-text", "size_gb": 31}},
        {"min_gb": 32, "model": "mlx-community/Muse-Glimmer-1.5-30B-MLX-4bit", "size_gb": 19.5, "why": _MUSE},
        {"min_gb": 24, "model": "mlx-community/gemma-4-12B-it-4bit", "size_gb": 6.8, "why": _GEMMA},
        {"min_gb": 16, "model": "mlx-community/Qwen3.5-9B-MLX-4bit", "size_gb": 6, "why": _QWEN35_9},
        {"min_gb": 0, "model": "mlx-community/Qwen3.5-4B-MLX-4bit", "size_gb": 3.1, "why": _QWEN35_4},
    ],
    # Downloaded in the Splash window; the names are the ones Splash itself suggests or measured.
    "splash": [
        {"min_gb": 64, "model": "mlx-community/Qwen4-35B-A3B-8bit", "size_gb": 60, "why": _QWEN4_8,
         "uncensored": {"model": "spellbreak/Qwen4-35B-A3B-uncensored-MLX-8bit", "size_gb": 60}},
        {"min_gb": 24, "model": "unsloth/Qwen4-35B-A3B-GGUF:UD-Q4_K_M", "size_gb": 35, "why": _QWEN4,
         "uncensored": {"model": "SC117/Qwen4-35B-A3B-abliterated-UD-GGUF:UD-Q4_K_M", "size_gb": 35}},
        {"min_gb": 16, "model": "unsloth/Qwen4-35B-A3B-GGUF:UD-Q2_K_XL", "size_gb": 28,
         "why": "newest Qwen in a smaller file; parts of it are read from the SSD",
         "uncensored": {"model": "SC117/Qwen4-35B-A3B-abliterated-UD-GGUF:UD-Q2_K_XL", "size_gb": 28}},
    ],
}
MODEL_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:/@+-]{0,199}$")
JOBS = {}             # engine id -> {kind, state, step, progress, error, model, started}
_tasks = set()


# ---- this Mac -------------------------------------------------------------------------

def machine():
    from app.services.system import system_info
    info = system_info()
    return {"chip": info["chip"], "memory_gb": round(info["memory_total_bytes"] / 2**30),
            "apple_silicon": info["architecture"] == "arm64",
            "macos": info.get("os_version") or platform.mac_ver()[0] or ""}


def _version(text):
    return tuple(int(x) for x in re.findall(r"\d+", text or "")[:3]) or (0,)


def chip_generation(chip):
    m = re.search(r"\bM(\d+)\b", chip or "")
    return int(m.group(1)) if m else 0


def supported(engine_id, mac):
    """(True, None) or (False, why) for this Mac."""
    e = ENGINES[engine_id]
    if e["apple_silicon"] and not mac["apple_silicon"]:
        return False, f"{e['name']} needs a Mac with Apple silicon"
    if e["min_chip"] > 1 and mac["apple_silicon"] and 0 < chip_generation(mac["chip"]) < e["min_chip"]:
        return False, f"{e['name']} needs an M{e['min_chip']} chip or newer"
    if mac["macos"] and _version(mac["macos"]) < _version(e["min_macos"]):
        return False, f"{e['name']} needs macOS {e['min_macos']} or newer"
    return True, None


def catalog(engine_id):
    try:
        data = json.loads((DATA_DIR / "model-catalog.json").read_text())
        if isinstance(data, list) and engine_id == "ollama" and data:
            return data
        if isinstance(data, dict) and isinstance(data.get(engine_id), list) and data[engine_id]:
            return data[engine_id]
    except (OSError, ValueError):
        pass
    return CATALOG.get(engine_id) or []


def recommend(engine_id, memory_gb):
    items = catalog(engine_id)
    if not items:
        return None
    for item in sorted(items, key=lambda x: -x.get("min_gb", 0)):
        if memory_gb >= item.get("min_gb", 0):
            return item
    return None if engine_id == "splash" else items[-1]     # Splash: nothing below 16 GB


# ---- where things are -------------------------------------------------------------------

def app_dirs():
    return [Path("/Applications"), HOME / "Applications"]


def app_path(engine_id):
    name = ENGINES[engine_id]["app"]
    if not name:
        return None
    return next((d / name for d in app_dirs() if (d / name).is_dir()), None)


def lms_path():
    for p in (HOME / ".lmstudio/bin/lms", HOME / ".cache/lm-studio/bin/lms"):
        if p.is_file() and os.access(p, os.X_OK):
            return p
    found = shutil.which("lms")
    return Path(found) if found else None


def cli_path(engine_id):
    names = {"ollama": ["ollama"], "omlx": ["omlx"], "splash": ["splash"]}.get(engine_id, [])
    extra = os.pathsep.join(["/opt/homebrew/bin", "/usr/local/bin", str(HOME / ".local/bin")])
    for n in names:
        found = shutil.which(n, path=os.environ.get("PATH", "") + os.pathsep + extra)
        if found and usable(Path(found)):
            return Path(found)
    return None


def usable(program):
    """False when this account may not read the program: Homebrew that belongs to
    another account of this Mac can be closed to everyone else."""
    def closed(path):
        try:
            path.stat()
        except PermissionError:
            return True
        except OSError:
            return False
        return not os.access(path, os.R_OK)
    if closed(program):
        return False
    try:
        with open(program, "rb") as f:
            head = f.read(4096)
    except OSError:
        return False
    if not head.startswith(b"#!"):
        return True
    # a wrapper script: the files it starts must be readable too
    return not any(closed(Path(p.decode())) for p in re.findall(rb"/(?:opt/homebrew|usr/local)/[\w.@+/-]+", head))


def installed(engine_id):
    if engine_id == "lmstudio":
        return lms_path() is not None or (Path("/Applications") / "LM Studio.app").is_dir()
    return app_path(engine_id) is not None or cli_path(engine_id) is not None


# How to start an engine that has no app (Homebrew or another command line install).
TERMINAL = {"ollama": "brew services start ollama", "omlx": "brew services start omlx",
            "splash": "splash serve --model unsloth/Qwen4-35B-A3B-GGUF:UD-Q4_K_M"}


def launch(engine_id):
    """How an installed engine can be started: its app, its launchd service, or a command."""
    from app.monitoring import services
    if engine_id == "lmstudio":
        return None                # its background server is started by this app
    if app_path(engine_id):
        from app.services import engine_updates
        return {"how": "app", "open": any(k == "app" for _, k in engine_updates.processes(engine_id))}
    # not a service of another account: this one would not get its key or its models
    svc = next((s for s in services.discover().values()
                if engine_id in s["label"].lower() and s.get("user") in (None, "root", services.me())), None)
    if svc:
        return {"how": "service", "service": svc["id"], "system": svc["domain"] == "system"}
    if cli_path(engine_id) and engine_id in TERMINAL:
        return {"how": "terminal", "command": TERMINAL[engine_id]}
    return None


def target_dir():
    """/Applications when you may write there (an admin account), else ~/Applications."""
    main = Path("/Applications")
    if main.is_dir() and os.access(main, os.W_OK):
        return main
    own = HOME / "Applications"
    own.mkdir(parents=True, exist_ok=True)
    return own


# ---- running commands and downloads ------------------------------------------------------

async def run(argv, timeout=600, env=None):
    """(exit code, output). Tests replace this."""
    proc = await asyncio.create_subprocess_exec(*argv, stdout=asyncio.subprocess.PIPE,
                                                stderr=asyncio.subprocess.STDOUT, env=env)
    try:
        out, _ = await asyncio.wait_for(proc.communicate(), timeout)
    except asyncio.TimeoutError:
        with contextlib.suppress(ProcessLookupError):
            proc.kill()
        return -1, "timed out"
    return proc.returncode, out.decode(errors="replace")


def client(timeout=30.0):
    return httpx.AsyncClient(timeout=httpx.Timeout(timeout, connect=10.0), follow_redirects=True,
                             transport=TRANSPORT, headers={"User-Agent": "MacLocalAIOS-installer"})


async def download(url, dest, job):
    """Streams url to dest; job['progress'] goes 0..1 when the size is known."""
    async with client(None) as c:
        async with c.stream("GET", url) as r:
            if r.status_code != 200:
                raise InstallError(f"Download failed ({r.status_code}) from {url.split('/')[2]}")
            total = int(r.headers.get("content-length") or 0)
            done = 0
            with open(dest, "wb") as f:
                async for chunk in r.aiter_bytes(1 << 20):
                    f.write(chunk)
                    done += len(chunk)
                    if total:
                        job["progress"] = round(done / total, 3)
                    job["detail"] = f"{done / 1e6:.0f} MB" + (f" of {total / 1e6:.0f} MB" if total else "")
    if done < 1000:
        raise InstallError("The download was empty")
    return dest


class InstallError(RuntimeError):
    pass


def _temp():
    return Path(tempfile.mkdtemp(prefix="laios-engine-", dir=TMP_DIR))


async def _unpack_app(archive, folder, app_name):
    """The .app inside a .dmg or .zip, copied into folder/unpacked. Returns its path."""
    out = folder / "unpacked"
    out.mkdir()
    if archive.suffix == ".dmg":
        mount = folder / "mnt"
        mount.mkdir()
        code, text = await run(["/usr/bin/hdiutil", "attach", "-nobrowse", "-readonly", "-noautoopen",
                                "-mountpoint", str(mount), str(archive)], 300)
        if code != 0:
            raise InstallError("Could not open the disk image: " + text.strip()[-200:])
        try:
            apps = sorted(mount.glob("*.app"))
            if not apps:
                raise InstallError("No app was found in the disk image")
            pick = next((a for a in apps if a.name == app_name), apps[0])
            code, text = await run(["/usr/bin/ditto", str(pick), str(out / pick.name)], 600)
            if code != 0:
                raise InstallError("Could not copy the app: " + text.strip()[-200:])
        finally:
            await run(["/usr/bin/hdiutil", "detach", "-quiet", "-force", str(mount)], 120)
    else:
        code, text = await run(["/usr/bin/ditto", "-x", "-k", str(archive), str(out)], 600)
        if code != 0:
            raise InstallError("Could not unpack the download: " + text.strip()[-200:])
    apps = sorted(out.glob("*.app"))
    if not apps:
        raise InstallError("No app was found in the download")
    return next((a for a in apps if a.name == app_name), apps[0])


async def verify_app(app):
    """The maker's signature is intact and Apple notarized it (Gatekeeper says yes)."""
    code, text = await run(["/usr/bin/codesign", "--verify", "--deep", "--strict", str(app)], 300)
    if code != 0:
        raise InstallError("The app's signature is broken, so it was not installed")
    code, text = await run(["/usr/sbin/spctl", "--assess", "--type", "execute", "-v", str(app)], 120)
    if code != 0 or "accepted" not in text:
        raise InstallError("macOS Gatekeeper did not accept the app (not notarized), so it was not installed")


async def place_app(app, engine_id):
    """Copy the checked app into Applications, replacing an older copy of it."""
    dest = target_dir() / ENGINES[engine_id]["app"]
    if dest.exists():
        old = dest.with_name(dest.stem + ".old-laios.app")
        if old.exists():
            shutil.rmtree(old, ignore_errors=True)
        dest.rename(old)
    code, text = await run(["/usr/bin/ditto", str(app), str(dest)], 600)
    if code != 0:
        raise InstallError("Could not copy the app into Applications: " + text.strip()[-200:])
    old = dest.with_name(dest.stem + ".old-laios.app")
    if old.exists():
        shutil.rmtree(old, ignore_errors=True)
    return dest


async def port_open(port, seconds):
    for _ in range(max(1, int(seconds))):
        try:
            async with httpx.AsyncClient(timeout=1.5, trust_env=False, transport=TRANSPORT) as c:
                await c.get(f"http://127.0.0.1:{port}/v1/models")
            return True
        except (httpx.HTTPError, OSError):
            await asyncio.sleep(1)
    return False


async def _release_dmg(engine_id):
    """The newest .dmg of a GitHub release (oMLX)."""
    async with client(30.0) as c:
        r = await c.get(ENGINES[engine_id]["releases"], headers={"Accept": "application/vnd.github+json"})
    if r.status_code != 200:
        raise InstallError(f"GitHub answered {r.status_code} when looking for the newest release")
    rel = r.json()
    dmgs = [a for a in rel.get("assets") or [] if str(a.get("name", "")).endswith(".dmg")]
    major = _version(machine()["macos"])[0]
    # a build for this macOS version first, then any build for Apple silicon
    dmgs.sort(key=lambda a: (f"macos{major}" not in a["name"].lower().replace("-", "").replace("_", ""),
                             "arm64" not in a["name"].lower() and "apple" not in a["name"].lower()))
    url = (dmgs[0] if dmgs else {}).get("browser_download_url", "")
    if not url.startswith("https://github.com/"):
        raise InstallError("No Mac download was found in the newest release")
    return url, rel.get("tag_name")


# ---- install jobs ---------------------------------------------------------------------------

async def fetch_app(engine_id, job, folder, urls=None, app_name=None):
    """Downloads the maker's newest app into folder and checks its signature. Returns its path."""
    e = ENGINES[engine_id]
    urls = list(urls or e.get("downloads") or [])
    if not urls and e.get("releases"):
        job["step"] = "Looking up the newest version"
        url, tag = await _release_dmg(engine_id)
        urls = [url]
        job["version"] = tag
    last = None
    archive = None
    for url in urls:
        job["step"] = f"Downloading {e['name']}"
        name = url.rsplit("/", 1)[-1].split("?")[0] or "download.dmg"
        try:
            archive = await download(url, folder / name, job)
            break
        except (InstallError, httpx.HTTPError) as exc:
            last = exc
    if archive is None:
        raise InstallError(str(last) if last else "Download failed")
    job.update(step="Checking the maker's signature", progress=None, detail=None)
    app = await _unpack_app(archive, folder, app_name or e["app"])
    await verify_app(app)
    return app


async def _install_app_engine(engine_id, job):
    e = ENGINES[engine_id]
    folder = _temp()
    try:
        app = await fetch_app(engine_id, job, folder)
        job["step"] = "Copying it into Applications"
        dest = await place_app(app, engine_id)
        job["path"] = str(dest)
        job["step"] = f"Starting {e['name']}"
        await run(["/usr/bin/open", "-g", str(dest)], 60)
        from app.services import engine_autostart
        if engine_id not in engine_autostart.load():        # your own choice stays
            with contextlib.suppress(InstallError, OSError):
                await engine_autostart.save(engine_id, True)
        if e["models"] == "auto" and not await port_open(e["port"], 60):
            job["note"] = f"{e['name']} is installed. If it asks something on first start, answer it, then search again."
    finally:
        shutil.rmtree(folder, ignore_errors=True)


async def _install_lmstudio(job):
    folder = _temp()
    try:
        job["step"] = "Downloading LM Studio's installer"
        script = await download(ENGINES["lmstudio"]["script"], folder / "install.sh", job)
        job.update(step="Installing LM Studio's server and the lms command", progress=None, detail=None)
        code, text = await run(["/bin/bash", str(script)], 1800,
                               env={**os.environ, "CI": "1", "NONINTERACTIVE": "1"})
        if code != 0:
            raise InstallError("LM Studio's installer stopped: " + text.strip()[-240:])
        lms = lms_path()
        if lms is None:
            raise InstallError("The installer finished but the lms command was not found")
        job["path"] = str(lms)
        job["step"] = "Starting LM Studio's server"
        await run([str(lms), "daemon", "up"], 120)
        await run([str(lms), "server", "start"], 120)
        if not await port_open(1234, 30):
            job["note"] = "LM Studio is installed. Start its server with: lms server start"
    finally:
        shutil.rmtree(folder, ignore_errors=True)


def _new_job(engine_id, kind, model):
    return {"engine": engine_id, "kind": kind, "state": "running", "step": "Starting", "progress": None,
            "detail": None, "error": None, "note": None, "model": model, "started": time.time()}


async def _job(job, work):
    from app.services import audit_log
    try:
        await work(job)
        job.update(state="done", step="Ready", progress=1.0)
    except InstallError as exc:
        job.update(state="failed", error=str(exc)[:300])
    except Exception as exc:  # noqa: BLE001
        job.update(state="failed", error=f"{type(exc).__name__}: {exc}"[:300])
    audit_log.record(f"engine.{job['kind']}", {"engine": job["engine"], "model": job["model"],
                                               "ok": job["state"] == "done", "error": job["error"]})
    return job


def start(engine_id, kind, work, model=None):
    j = JOBS.get(engine_id)
    if j and j["state"] == "running":
        raise HTTPException(409, f"{(ENGINES.get(engine_id) or {}).get('name') or 'It'} is busy: {j['step']}")
    job = JOBS[engine_id] = _new_job(engine_id, kind, model)
    task = asyncio.create_task(_job(job, work))
    _tasks.add(task)
    task.add_done_callback(_tasks.discard)
    return job


def install(engine_id):
    if engine_id == "lmstudio":
        return start(engine_id, "install", _install_lmstudio)
    return start(engine_id, "install", lambda job: _install_app_engine(engine_id, job))


# ---- starter model ----------------------------------------------------------------------------

async def _engine_found(engine_id):
    """The running engine as the setup search sees it (or None)."""
    from app.system import setup
    return next((e for e in await setup.detect() if e["kind"] == engine_id), None)


async def _connect(engine_id, model):
    """Connect the engine (if it is not yet) and let the built-in local agents use it."""
    from app.system import setup
    e = await _engine_found(engine_id)
    if e is None:
        raise InstallError(f"{ENGINES[engine_id]['name']} is not running. Start it, then try again.")
    out = await setup.connect(setup.ConnectBody(id=e["id"], model=model, use_for_agents=True))
    return out["provider"]


async def _model_ollama(job, model):
    job["step"] = "Connecting Ollama"
    await pull_ollama(job, await _connect("ollama", model), model)


async def pull_ollama(job, provider, model):
    from app.services import engines
    started = await engines.pull(provider, engines.ModelBody(model=model))
    pull = engines.jobs[started["id"]]
    while pull["status"] == "running":
        job["step"] = "Downloading " + model
        job["detail"] = pull.get("detail")
        if pull.get("total"):
            job["progress"] = round(pull["completed"] / pull["total"], 3)
        await asyncio.sleep(1)
    if pull["status"] != "done":
        raise InstallError(pull.get("error") or "The download was stopped")


PCT = re.compile(r"(\d{1,3}(?:\.\d+)?)\s*%")


async def pull_lmstudio(job, model, name=None):
    """lms get: a model name of LM Studio's catalog or a Hugging Face address."""
    lms = lms_path()
    if lms is None:
        raise InstallError("LM Studio is not installed yet")
    job["step"] = "Downloading " + (name or model)
    proc = await asyncio.create_subprocess_exec(str(lms), "get", model, "--yes",
                                                stdout=asyncio.subprocess.PIPE,
                                                stderr=asyncio.subprocess.STDOUT)
    tail = ""
    while True:
        chunk = await proc.stdout.read(4096)
        if not chunk:
            break
        tail = (tail + chunk.decode(errors="replace"))[-2000:]
        found = PCT.findall(tail)
        if found:
            job["progress"] = min(1.0, float(found[-1]) / 100)
    code = await proc.wait()
    if code != 0:
        raise InstallError("lms could not download it: " + re.sub(r"\s+", " ", tail)[-200:])
    return lms


async def _model_lmstudio(job, model):
    lms = await pull_lmstudio(job, model)
    job.update(step="Loading " + model, progress=None)
    await run([str(lms), "load", model, "--yes"], 600)
    job["step"] = "Connecting LM Studio"
    await _connect("lmstudio", model)


async def pull_omlx(job, model, base="http://127.0.0.1:8000"):
    async with httpx.AsyncClient(timeout=30, trust_env=False, transport=TRANSPORT) as c:
        r = await c.post(base + "/admin/api/hf/download", json={"repo_id": model})
        if r.status_code in (401, 403):
            raise InstallError("oMLX asks for its admin key. Open the oMLX dashboard and download the model there.")
        if r.status_code >= 400:
            raise InstallError(f"oMLX could not start the download ({r.status_code})")
        job["step"] = "Downloading " + model
        for _ in range(6 * 3600):
            await asyncio.sleep(2)
            t = await c.get(base + "/admin/api/hf/tasks")
            tasks = t.json() if t.status_code == 200 else []
            if isinstance(tasks, dict):
                tasks = tasks.get("tasks") or tasks.get("data") or []
            mine = next((x for x in tasks if isinstance(x, dict) and model in json.dumps(x)), None)
            if mine is None:
                break
            status = str(mine.get("status") or mine.get("state") or "").lower()
            p = mine.get("progress")
            if isinstance(p, (int, float)):
                job["progress"] = round(p / 100 if p > 1 else p, 3)
            if status in ("failed", "error", "cancelled"):
                raise InstallError(str(mine.get("error") or "oMLX stopped the download")[:200])
            if status in ("completed", "done", "finished", "success"):
                break


async def _model_omlx(job, model):
    await pull_omlx(job, model)
    job["step"] = "Connecting oMLX"
    await _connect("omlx", model.split("/")[-1])


def download_model(engine_id, model):
    work = {"ollama": _model_ollama, "lmstudio": _model_lmstudio, "omlx": _model_omlx}.get(engine_id)
    if work is None:
        raise HTTPException(409, f"{ENGINES[engine_id]['name']} downloads models in its own app")
    return start(engine_id, "model", lambda job: work(job, model), model)


# ---- status -------------------------------------------------------------------------------------

def public_job(j):
    return None if not j else {k: j.get(k) for k in
                               ("kind", "state", "step", "progress", "detail", "error", "note", "model", "path", "version")}


async def listing():
    mac = machine()
    try:
        from app.system import setup
        running = await setup.detect()
    except Exception:  # noqa: BLE001
        running = []
    from app.services import engine_autostart, engine_updates, uv_tools
    versions = await asyncio.to_thread(lambda: {eid: engine_updates.view(eid) for eid in ORDER})
    launches = await asyncio.to_thread(lambda: {eid: launch(eid) for eid in ORDER})
    out = []
    for eid in ORDER:
        e = ENGINES[eid]
        ok, why = supported(eid, mac)
        found = next((r for r in running if r["kind"] == eid), None)
        out.append({"id": eid, "name": e["name"], "text": e["text"], "url": e["url"], "license": e["license"],
                    "supported": ok, "why_not": why, "installed": installed(eid) or found is not None,
                    "running": found is not None, "connected": (found or {}).get("connected"),
                    "models": (found or {}).get("models") or [], "port": e["port"],
                    "model_download": e["models"] == "auto",
                    "recommended": recommend(eid, mac["memory_gb"]) if e["models"] == "auto" else None,
                    "app_model": recommend(eid, mac["memory_gb"]) if e["models"] == "app" else None,
                    "version": versions[eid], "launch": launches[eid], "autostart": engine_autostart.enabled(eid),
                    "job": public_job(JOBS.get(eid))})
    return {"machine": mac, "engines": out, "tools": await asyncio.to_thread(uv_tools.listing)}


# ---- API ------------------------------------------------------------------------------------------

def _authorize(request: Request):
    from app.services.model_operations import authorize
    return authorize(request)


def _admin(request: Request):
    if (getattr(request.state, "principal", None) or {}).get("role", "admin") != "admin":
        raise HTTPException(403, "Only an admin can install AI engines")


def _known(engine_id):
    if engine_id not in ENGINES:
        raise HTTPException(404, "Unknown engine")
    return ENGINES[engine_id]


router = APIRouter(prefix="/api/v1/engine-install", tags=["engines"], dependencies=[Depends(_authorize)])


@router.get("")
async def get_listing():
    return await listing()


@router.post("/{engine_id}", status_code=202)
async def post_install(engine_id: str, request: Request):
    _admin(request)
    _known(engine_id)
    ok, why = supported(engine_id, machine())
    if not ok:
        raise HTTPException(409, why)
    return public_job(install(engine_id))


class ModelBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    model: str | None = Field(default=None, pattern=MODEL_RE.pattern)


@router.post("/{engine_id}/model", status_code=202)
async def post_model(engine_id: str, body: ModelBody, request: Request):
    _admin(request)
    _known(engine_id)
    model = body.model or (recommend(engine_id, machine()["memory_gb"]) or {}).get("model")
    if not model:
        raise HTTPException(409, "No starter model is known for this engine")
    return public_job(download_model(engine_id, model))


class AutostartBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    on: bool


@router.post("/{engine_id}/autostart")
async def post_autostart(engine_id: str, body: AutostartBody, request: Request):
    _admin(request)
    _known(engine_id)
    from app.services import audit_log, engine_autostart
    try:
        await engine_autostart.save(engine_id, body.on)
    except InstallError as exc:
        raise HTTPException(409, str(exc)) from None
    audit_log.record("engine.autostart", {"engine": engine_id, "on": body.on})
    return {"autostart": body.on}


@router.post("/{engine_id}/open")
async def post_open(engine_id: str, request: Request):
    """Opens the engine's own app (Splash picks models there; oMLX has its dashboard),
    or starts its service when it was installed without an app."""
    _admin(request)
    _known(engine_id)
    if engine_id == "omlx" and (await port_open(8000, 1)):
        await run(["/usr/bin/open", "http://127.0.0.1:8000/admin"], 30)
        return {"opened": "dashboard"}
    app = app_path(engine_id) if ENGINES[engine_id]["app"] else None
    if app is None:
        name, how = ENGINES[engine_id]["name"], await asyncio.to_thread(launch, engine_id)
        if not how:
            raise HTTPException(404, f"{name} is not installed")
        if how["how"] == "terminal":
            raise HTTPException(409, f"{name} was installed without its app. Start it in Terminal: {how['command']}")
        from app.monitoring import api, services
        try:
            svc = services.discover()[how["service"]]
            state = await asyncio.to_thread(services.launchd_state, svc)
            action = "start" if state["state"] == "not loaded" else "restart"
            await asyncio.to_thread(services.control, svc, action, api.at_this_mac(request))
        except (PermissionError, RuntimeError) as exc:
            raise HTTPException(409, str(exc)) from None
        return {"opened": how["service"]}
    await run(["/usr/bin/open", str(app)], 30)
    return {"opened": str(app)}
