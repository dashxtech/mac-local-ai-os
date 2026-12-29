"""Helper model: a small local model for the work in the background.

Memory learning, conversation notes, search queries, checking web results,
export titles, the smart privacy check and settings from chat all go to a
small model (Qwen3 4B, about 3 GB of memory) that runs next to the main one.
The main model only chats, so background work never makes a conversation
wait and runs faster on the small model.

It runs as its own process (mlx-lm's OpenAI-compatible server on 127.0.0.1),
starts when needed and stops after HELPER_IDLE seconds without work. Nothing
leaves the Mac. Without it everything still works on the main local model.
"""
import asyncio
import json
import logging
import os
import re
import subprocess
import sys
import time

import httpx
import psutil
from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field

from app.core.config import DATA_DIR
from app.services import audit_log

log = logging.getLogger(__name__)

CATALOG = {
    "qwen3-4b": {"label": "Qwen3 4B Instruct (4-bit)", "ram_gb": 3.0, "download_gb": 2.3,
                 "repos": ["lmstudio-community/Qwen3-4B-Instruct-2507-MLX-4bit",
                           "mlx-community/Qwen3-4B-Instruct-2507-4bit"],
                 "text": "Recommended. Good in Polish and English, reliable JSON."},
    "qwen3-1.7b": {"label": "Qwen3 1.7B (4-bit)", "ram_gb": 1.3, "download_gb": 1.0,
                   "repos": ["mlx-community/Qwen3-1.7B-4bit", "Qwen/Qwen3-1.7B-MLX-4bit"],
                   "text": "For Macs with 16 GB or less. Faster, weaker at picking facts.",
                   "no_think": True},
}
PORT = int(os.environ.get("LOCAL_AI_HELPER_PORT", "8093"))
HELPER_IDLE = 15 * 60
START_TIMEOUT = 120
TIMEOUT = 60
SETTINGS = DATA_DIR / "helper-model.json"
LOG = DATA_DIR / "helper-model.log"
JOB = {"state": "idle", "step": "", "error": None, "log": [], "started": None, "finished": None}

# Tests replace these.
FETCH = None          # async fn(path, payload or None) -> dict
STARTER = None        # fn(repo) -> process-like object with .poll() / .kill()

_state = {"proc": None, "repo": None, "last_used": 0.0, "starting": None, "watch": None}
_lock = asyncio.Lock()


# ---- settings -----------------------------------------------------------------------

def recommended():
    try:
        total = psutil.virtual_memory().total / 1024 ** 3
    except Exception:  # noqa: BLE001
        total = 32
    return "qwen3-4b" if total >= 24 else "qwen3-1.7b"


def settings():
    try:
        raw = json.loads(SETTINGS.read_text())
    except (OSError, ValueError):
        raw = {}
    model = raw.get("model") if raw.get("model") in CATALOG else recommended()
    repo = raw.get("repo") if raw.get("repo") in CATALOG[model]["repos"] else None
    return {"enabled": raw.get("enabled") is True, "model": model, "repo": repo}


def save_settings(new):
    data = {**settings(), **new}
    SETTINGS.parent.mkdir(parents=True, exist_ok=True)
    tmp = SETTINGS.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, indent=1))
    os.replace(tmp, SETTINGS)
    return data


def supported():
    from app.services import voice
    return voice.supported() or STARTER is not None


def mlx_lm_installed():
    if STARTER is not None:
        return True
    from app.services import voice
    py = voice.target_python()
    try:
        return subprocess.run([py, "-c", "import mlx_lm"], capture_output=True, timeout=30).returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


def ready():
    """Installed and switched on (it may still be stopped: it starts on demand)."""
    s = settings()
    return bool(s["enabled"] and s["repo"])


def running():
    p = _state["proc"]
    return p is not None and p.poll() is None


# ---- process -------------------------------------------------------------------------

def _start_process(repo):
    if STARTER is not None:
        return STARTER(repo)
    from app.services import voice
    env = {k: v for k, v in os.environ.items() if not k.startswith("PYTHON")}
    env["HF_HUB_OFFLINE"] = "1"            # downloaded at install; never fetch while working
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    out = open(LOG, "ab")
    try:
        return subprocess.Popen(
            [voice.target_python(), "-m", "mlx_lm.server", "--model", repo,
             "--host", "127.0.0.1", "--port", str(PORT)],
            stdout=out, stderr=out, env=env, cwd=str(DATA_DIR), start_new_session=True)
    finally:
        out.close()


async def _fetch(path, payload=None):
    if FETCH is not None:
        return await FETCH(path, payload)
    async with httpx.AsyncClient(base_url=f"http://127.0.0.1:{PORT}", timeout=TIMEOUT) as client:
        r = await (client.post(path, json=payload) if payload is not None else client.get(path))
        r.raise_for_status()
        return r.json()


async def _wait_up(deadline):
    while time.monotonic() < deadline:
        if not running():
            return False
        try:
            await _fetch("/v1/models")
            return True
        except Exception:  # noqa: BLE001 - still loading
            await asyncio.sleep(0.5)
    return False


async def ensure_running(wait=True):
    """Starts the helper if needed. wait=False only kicks the start off."""
    s = settings()
    if not (s["enabled"] and s["repo"]):
        return False
    if running() and _state["repo"] == s["repo"] and _state["starting"] is None:
        return True

    async def start():
        try:
            if not running() or _state["repo"] != s["repo"]:
                stop()
                _state["proc"] = _start_process(s["repo"])
                _state["repo"] = s["repo"]
                _state["last_used"] = time.monotonic()
                log.info("helper model starting: %s", s["repo"])
            ok = await _wait_up(time.monotonic() + START_TIMEOUT)
            if not ok:
                log.warning("helper model did not start (see %s)", LOG)
                stop()
            else:
                _watch_idle()
            return ok
        finally:
            _state["starting"] = None

    if _state["starting"] is None:
        _state["starting"] = asyncio.get_running_loop().create_task(start())
    task = _state["starting"]
    if not wait:
        return False
    return await asyncio.shield(task)


def stop():
    p = _state["proc"]
    _state["proc"] = None
    if p is not None and p.poll() is None:
        try:
            p.kill()
        except (OSError, ProcessLookupError):
            pass
        log.info("helper model stopped")


def _watch_idle():
    if _state["watch"] is not None and not _state["watch"].done():
        return

    async def watch():
        while running():
            idle = time.monotonic() - _state["last_used"]
            if idle >= HELPER_IDLE and not _lock.locked():
                stop()
                return
            await asyncio.sleep(max(5.0, HELPER_IDLE - idle))
    _state["watch"] = asyncio.get_running_loop().create_task(watch())


# ---- using it ---------------------------------------------------------------------------

THINK_RE = re.compile(r"<think>.*?</think>", re.S)


async def complete(messages, max_tokens=600, temperature=0):
    s = settings()
    msgs = list(messages)
    if CATALOG[s["model"]].get("no_think") and msgs and msgs[0]["role"] == "system":
        msgs[0] = {**msgs[0], "content": msgs[0]["content"] + "\n/no_think"}
    async with _lock:
        _state["last_used"] = time.monotonic()
        try:
            res = await asyncio.wait_for(_fetch("/v1/chat/completions", {
                "model": s["repo"], "messages": msgs, "temperature": temperature,
                "max_tokens": max_tokens, "stream": False}), TIMEOUT)
        finally:
            _state["last_used"] = time.monotonic()
    text = ((res.get("choices") or [{}])[0].get("message") or {}).get("content") or ""
    return THINK_RE.sub("", text).strip()


async def judge(wait):
    """(judge function, release) like research_judge, or None when the helper can't
    take it now. wait=True (background work) starts it and waits; wait=False (a chat
    is waiting) uses it only if it is already up, and kicks off a start otherwise."""
    if not ready():
        return None
    try:
        ok = await ensure_running(wait=wait)
    except Exception as exc:  # noqa: BLE001
        log.info("helper model unavailable: %s", exc)
        return None
    if not ok:
        return None

    async def fn(msgs):
        from app.services.ai_gateway import JUDGE_TOKENS
        return await complete(msgs, max_tokens=max(JUDGE_TOKENS, 600))
    return fn, (lambda: None)


# ---- install -----------------------------------------------------------------------------

def _install_sync(model):
    from app.services import voice
    JOB.update(state="running", step="Installing the model runner (mlx-lm)", error=None, log=[],
               started=time.time(), finished=None)
    try:
        if not mlx_lm_installed():
            py = voice.target_python()
            uv = voice._uv()
            cmd = [uv, "pip", "install", "--python", py, "mlx-lm"] if uv else [py, "-m", "pip", "install", "mlx-lm"]
            if not voice._run(cmd, JOB, 1800):
                raise RuntimeError("installing mlx-lm failed")
        info = CATALOG[model]
        code = ("import sys\nfrom huggingface_hub import snapshot_download\n"
                "print(snapshot_download(sys.argv[1]))")
        repo = None
        for candidate in info["repos"]:
            JOB["step"] = f"Downloading {info['label']} (about {info['download_gb']} GB)"
            if voice._run([voice.target_python(), "-c", code, candidate], JOB, 3600):
                repo = candidate
                break
        if not repo:
            raise RuntimeError("downloading the helper model failed")
        save_settings({"model": model, "repo": repo, "enabled": True})
        JOB.update(state="done", step=f"{info['label']} is ready. It starts when the app needs it.")
    except (OSError, subprocess.SubprocessError, RuntimeError) as exc:
        JOB.update(state="failed", error=str(exc))
    finally:
        JOB["finished"] = time.time()


# ---- API ---------------------------------------------------------------------------------

def _authorize(request: Request):
    from app.services.model_operations import authorize
    return authorize(request)


def _admin(request: Request):
    principal = getattr(request.state, "principal", None) or {}
    if principal.get("role", "admin") != "admin":
        raise HTTPException(403, "Only an admin can change the helper model")


router = APIRouter(prefix="/api/v1/helper-model", tags=["helper-model"], dependencies=[Depends(_authorize)])


def status():
    s = settings()
    mem = None
    if running():
        try:
            from app.services import ram
            mem = ram._size(psutil.Process(_state["proc"].pid))
        except Exception:  # noqa: BLE001
            mem = None
    return {**s, "installed": bool(s["repo"]), "running": running(),
            "starting": _state["starting"] is not None, "memory_bytes": mem,
            "idle_minutes": HELPER_IDLE // 60, "supported": supported(), "recommended": recommended(),
            "catalog": [{"id": k, **{x: v for x, v in c.items() if x != "repos"}} for k, c in CATALOG.items()],
            "job": {k: v for k, v in JOB.items() if k != "log"} | {"log": JOB["log"][-12:]}}


@router.get("")
async def get_helper():
    return await asyncio.to_thread(status)


class HelperBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    enabled: bool
    model: str = Field(pattern=r"^[a-z0-9.\-]{1,30}$")


@router.put("")
async def put_helper(body: HelperBody, request: Request):
    _admin(request)
    if body.model not in CATALOG:
        raise HTTPException(422, "Unknown helper model")
    s = settings()
    changes = {"enabled": body.enabled, "model": body.model}
    if body.model != s["model"]:
        changes["repo"] = None          # the other model has to be downloaded first
        stop()
    save_settings(changes)
    if not body.enabled:
        stop()
    audit_log.record("helper_model.settings", {"enabled": body.enabled, "model": body.model})
    return await asyncio.to_thread(status)


@router.post("/install")
async def install(request: Request):
    _admin(request)
    if not supported():
        raise HTTPException(409, "The helper model needs a Mac with Apple Silicon")
    if JOB["state"] != "running":
        audit_log.record("helper_model.install", {"model": settings()["model"]})
        asyncio.get_running_loop().run_in_executor(None, _install_sync, settings()["model"])
        await asyncio.sleep(0.05)
    return await asyncio.to_thread(status)


@router.post("/stop")
async def stop_now(request: Request):
    _admin(request)
    stop()
    return await asyncio.to_thread(status)


@router.post("/test")
async def test(request: Request):
    """Starts it (if needed) and asks one short question; shows how fast it answers."""
    _admin(request)
    if not ready():
        raise HTTPException(409, "Install and switch on the helper model first")
    t = time.monotonic()
    if not await ensure_running(wait=True):
        raise HTTPException(503, "The helper model did not start (see data/helper-model.log)")
    started = time.monotonic() - t
    t = time.monotonic()
    text = await complete([{"role": "system", "content": 'Answer with JSON only: {"ok": true, "word": "<one word>"}'},
                           {"role": "user", "content": "Say hello in Polish."}], max_tokens=40)
    return {**(await asyncio.to_thread(status)), "test": {"answer": text[:200], "start_seconds": round(started, 1),
                                                       "answer_seconds": round(time.monotonic() - t, 2)}}
