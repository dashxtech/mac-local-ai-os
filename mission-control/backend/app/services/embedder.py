"""Built-in embedding model: search by meaning without any extra engine.

bge-m3 (MIT, many languages) runs on MLX in its own small process
(embed_worker.py), next to whatever engine does the chat, e.g. Splash, which
has no embeddings. It starts when Knowledge needs it and stops after IDLE
seconds without work. The model is downloaded only when chosen (Brain page,
Settings > Add-ons or the installer). Nothing leaves the Mac.
"""
import asyncio
import logging
import os
import socket
import subprocess
import time
from pathlib import Path

import httpx

from app.core.config import DATA_DIR

log = logging.getLogger(__name__)

ID = "builtin"
MODEL = "bge-m3"
REPO = "mlx-community/bge-m3-mlx-fp16"
FILES = ["config.json", "tokenizer.json", "model.safetensors"]
# tokenizers 1.0 has another API, and mlx-lm (the helper model) needs 0.x too
PACKAGES = ["mlx", "tokenizers>=0.20,<1", "huggingface_hub"]
CHECK = "import mlx.core, huggingface_hub\nfrom tokenizers import Tokenizer\nTokenizer.encode_batch"
DOWNLOAD_BYTES = 1_160_000_000
IDLE = 10 * 60
START_TIMEOUT = 90
LOG = DATA_DIR / "embedder.log"
WORKER = Path(__file__).with_name("embed_worker.py")
JOB = {"state": "idle", "step": "", "error": None, "log": [], "started": None, "finished": None,
       "use": False}

STARTER = None       # tests: fn(folder, port) -> process-like object
TRANSPORT = None     # tests: mock transport instead of the real port

_state = {"proc": None, "port": None, "last_used": 0.0, "starting": None, "watch": None}
_tasks = set()


class EmbedderError(RuntimeError):
    pass


def supported():
    from app.services import voice
    return STARTER is not None or voice.supported()


def folder():
    """The downloaded model (all files complete) or None."""
    from app.services import voice
    try:
        snaps = sorted((voice.hf_folder(REPO) / "snapshots").iterdir(), key=lambda p: -p.stat().st_mtime)
    except OSError:
        return None
    return next((s for s in snaps if all((s / f).exists() for f in FILES)), None)


def installed():
    return folder() is not None


def running():
    p = _state["proc"]
    return p is not None and p.poll() is None


# ---- process ---------------------------------------------------------------------

def _free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _start_process(path, port):
    if STARTER is not None:
        return STARTER(path, port)
    from app.services import voice
    env = {k: v for k, v in os.environ.items() if not k.startswith("PYTHON")}
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    with open(LOG, "wb") as out:
        return subprocess.Popen([voice.target_python(), str(WORKER), str(path), str(port)],
                                stdout=out, stderr=out, env=env, cwd=str(DATA_DIR), start_new_session=True)


def client(timeout=300):
    return httpx.AsyncClient(base_url=f"http://127.0.0.1:{_state['port']}", trust_env=False,
                             timeout=httpx.Timeout(timeout, connect=5.0), transport=TRANSPORT)


async def _start():
    try:
        path = await asyncio.to_thread(folder)
        if path is None:
            raise EmbedderError("The built-in embedding model is not downloaded yet")
        stop()
        _state["port"] = _free_port()
        proc = _state["proc"] = _start_process(path, _state["port"])
        deadline = time.monotonic() + START_TIMEOUT
        while time.monotonic() < deadline and _state["proc"] is proc and proc.poll() is None:
            try:
                async with client(5) as c:
                    if (await c.get("/v1/models")).status_code == 200:
                        _state["last_used"] = time.monotonic()
                        _watch_idle()
                        return
            except httpx.HTTPError:
                pass             # still loading
            await asyncio.sleep(0.2)
        if _state["proc"] is proc:
            stop()
        raise EmbedderError("The built-in embedding model did not start (see data/embedder.log)")
    finally:
        _state["starting"] = None


async def ensure_running():
    _state["last_used"] = time.monotonic()
    if running() and _state["starting"] is None:
        return
    if _state["starting"] is None:
        task = _state["starting"] = asyncio.create_task(_start())
        # a caller may stop waiting; the start goes on and its error is not lost
        task.add_done_callback(lambda t: t.cancelled() or (t.exception() and log.warning("%s", t.exception())))
    await asyncio.shield(_state["starting"])


def stop():
    p = _state["proc"]
    _state["proc"] = None
    if p is not None and p.poll() is None:
        try:
            p.kill()
            p.wait(timeout=5)
        except (OSError, subprocess.SubprocessError):
            pass


def _watch_idle():
    if _state["watch"] is not None and not _state["watch"].done():
        return

    async def watch():
        while running():
            left = IDLE - (time.monotonic() - _state["last_used"])
            if left <= 0:
                stop()
                return
            await asyncio.sleep(max(1.0, left))
    _state["watch"] = asyncio.create_task(watch())


# ---- install ---------------------------------------------------------------------

def _install_sync():
    from app.services import voice
    try:
        py = voice.target_python()
        have = subprocess.run([py, "-c", CHECK],
                              capture_output=True, timeout=60).returncode == 0
        if not have:
            JOB["step"] = "Installing the model runner (MLX)"
            uv = voice._uv()
            cmd = [uv, "pip", "install", "--python", py] if uv else [py, "-m", "pip", "install"]
            if not voice._run([*cmd, *PACKAGES], JOB, 1800):
                raise EmbedderError("Installing MLX failed")
        JOB["step"] = f"Downloading {MODEL}"
        code = ("import sys\nfrom huggingface_hub import snapshot_download\n"
                "print(snapshot_download(sys.argv[1], allow_patterns=sys.argv[2:]))")
        if not voice._run([py, "-c", code, REPO, *FILES], JOB, 3 * 3600) or not installed():
            raise EmbedderError(f"Downloading {MODEL} failed. Check the internet connection and try again.")
    except (OSError, subprocess.SubprocessError) as exc:
        raise EmbedderError(f"{type(exc).__name__}: {exc}"[:200]) from exc


async def install():
    """Download if needed, then use it when no other model does the job."""
    from app.knowledge import embed, embed_engines
    try:
        if not installed():
            await asyncio.to_thread(_install_sync)
        JOB["step"] = "Trying the model"
        await ensure_running()
        s = embed.settings()
        if JOB["use"] or s["provider"] in ("none", "splash"):
            result = await embed_engines.apply({**s, "provider": ID, "model": MODEL})
            if not result["test"]["ok"]:
                raise EmbedderError(result["test"]["error"])
        JOB.update(state="done", step="Ready. It starts when the app needs it.")
    except Exception as exc:  # noqa: BLE001
        JOB.update(state="failed", error=str(exc)[:300])
    finally:
        JOB["finished"] = time.time()


def start_install(use=False):
    if JOB["state"] == "running":
        JOB["use"] = JOB["use"] or use
        return
    JOB.update(state="running", step="Starting", error=None, log=[], started=time.time(), finished=None, use=use)
    task = asyncio.create_task(install())
    _tasks.add(task)
    task.add_done_callback(_tasks.discard)


def public_job():
    """The shape the engine cards show (see engine_install.public_job)."""
    if JOB["state"] == "idle":
        return None
    progress = None
    if JOB["state"] == "running" and JOB["step"].startswith("Downloading"):
        from app.services import extras, voice
        progress = round(min(0.99, (extras._folder_bytes(voice.hf_folder(REPO) / "blobs") or 0) / DOWNLOAD_BYTES), 3)
    return {"kind": "embedding", "state": JOB["state"], "step": JOB["step"], "progress": progress,
            "detail": None, "error": JOB["error"], "note": None, "model": MODEL}


def remove():
    """Only on the user's click. Knowledge goes back to keywords if it used it."""
    from app.knowledge import embed
    from app.services import voice
    stop()
    removed = voice.remove_model(REPO)
    if embed.settings()["provider"] == ID:
        embed.save_settings({**embed.settings(), "provider": "none", "model": ""})
    JOB.update(state="idle", step="", error=None)
    return removed
