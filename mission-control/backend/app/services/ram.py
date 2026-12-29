"""What uses the Mac's memory: this app's pieces and the AI engines, side by side.

macOS counts GPU (Metal / MLX) memory in a process's "physical footprint", the
number Activity Monitor shows; plain RSS misses most of it. The footprint is
read with proc_pid_rusage (libproc), RSS is the fallback elsewhere.
"""
import ctypes
import ctypes.util
import logging
import os
import sys

import psutil
from fastapi import APIRouter, Depends, Request

log = logging.getLogger(__name__)

# (group id, label, test on a lower-case command line)
GROUPS = (
    ("helper", "Helper model (background work)", lambda c: "mlx_lm.server" in c or "mlx_lm server" in c),
    ("embedder", "Search by meaning (bge-m3)", lambda c: "embed_worker.py" in c and "python" in c),
    ("voice", "Natural voices (speech output)", lambda c: "tts_worker.py" in c and "python" in c),
    ("browser", "Agent browser", lambda c: "laios-browser-" in c),
    ("splash", "Splash (local model server)", lambda c: "splash" in c),
    ("ollama", "Ollama", lambda c: "ollama" in c),
    ("lmstudio", "LM Studio", lambda c: "lm studio" in c or "lmstudio" in c or "lms " in c),
    ("openwebui", "Open WebUI", lambda c: "open-webui" in c or "open_webui" in c or "openwebui" in c),
)
_libproc = None


def _footprint(pid):
    """Physical footprint in bytes (macOS), or None."""
    global _libproc
    if sys.platform != "darwin":
        return None
    try:
        if _libproc is None:
            _libproc = ctypes.CDLL(ctypes.util.find_library("proc") or "/usr/lib/libproc.dylib")
        buf = (ctypes.c_uint64 * 64)()          # rusage_info_v2 is smaller than this
        if _libproc.proc_pid_rusage(ctypes.c_int(pid), ctypes.c_int(2), ctypes.byref(buf)) != 0:
            return None
        # uuid (16 bytes = 2 words), user, system, idle wakeups, interrupt wakeups,
        # pageins, wired, resident, phys_footprint -> word 9
        return int(buf[9])
    except (OSError, AttributeError, ValueError):
        return None


def _size(proc):
    fp = _footprint(proc.pid)
    if fp:
        return fp
    try:
        return proc.memory_info().rss
    except (psutil.Error, OSError):
        return 0


def _cmd(proc):
    try:
        return " ".join(proc.cmdline()).lower()
    except (psutil.Error, OSError):
        return ""


def _whisper_loaded():
    try:
        from app.services import voice
        return voice.whisper_loaded()
    except Exception:  # noqa: BLE001
        return False


def breakdown():
    me = os.getpid()
    vm = psutil.virtual_memory()
    groups = {gid: {"id": gid, "label": label, "bytes": 0, "processes": 0} for gid, label, _ in GROUPS}
    app = {"id": "app", "label": "Mac Local AI OS (this app)", "bytes": 0, "processes": 0}
    seen = set()
    own = {me}
    try:
        own |= {c.pid for c in psutil.Process(me).children(recursive=True)}
    except psutil.Error:
        pass
    # whole process trees: a start script's python child belongs to its parent's group
    for proc in psutil.process_iter():
        if proc.pid in seen:
            continue
        cmd = _cmd(proc)
        hit = next((gid for gid, _, test in GROUPS if test(cmd)), None)
        if hit is None and proc.pid != me:
            continue
        tree = [proc]
        try:
            tree += proc.children(recursive=True)
        except psutil.Error:
            pass
        for p in tree:
            if p.pid in seen:
                continue
            seen.add(p.pid)
            sub = next((gid for gid, _, test in GROUPS if test(_cmd(p))), None) if p.pid != me else None
            target = groups[sub] if sub else (app if p.pid == me or (hit is None and p.pid in own) else groups[hit])
            target["bytes"] += _size(p)
            target["processes"] += 1
    rows = [app] + [g for g in groups.values() if g["processes"]]
    if _whisper_loaded():
        app["detail"] = "includes the speech recognition model (frees itself after 10 minutes unused)"
    voice_row = groups["voice"]
    if voice_row["processes"]:
        voice_row["detail"] = "stops by itself after 10 minutes unused"
    rows.sort(key=lambda r: r["bytes"], reverse=True)
    ours = sum(r["bytes"] for r in rows)
    return {"total": vm.total, "used": vm.total - vm.available, "percent": vm.percent,
            "rows": rows, "ours": ours, "other": max(0, (vm.total - vm.available) - ours),
            "can_free_voice": bool(voice_row["processes"]) or _whisper_loaded()}


# ---- API -------------------------------------------------------------------------

def _authorize(request: Request):
    from app.services.model_operations import authorize
    return authorize(request)


router = APIRouter(prefix="/api/v1/system/ram", tags=["system"], dependencies=[Depends(_authorize)])


@router.get("")
async def get_ram():
    import asyncio
    return await asyncio.to_thread(breakdown)


@router.post("/free-voice")
async def free_voice():
    """Unloads speech recognition and stops the voice worker (both start again when needed)."""
    import asyncio
    from app.services import voice
    freed = await voice.free_memory()
    out = await asyncio.to_thread(breakdown)
    return {**out, "freed": freed}
