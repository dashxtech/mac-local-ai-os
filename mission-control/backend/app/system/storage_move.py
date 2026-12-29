"""Move your downloaded models to an external SSD (and back).

Splash and the Model Hub load models from the Hugging Face cache
(~/.cache/huggingface/hub). Moving works in three safe steps:

1. Copy: the whole cache is copied to <SSD>/Mac Local AI OS/huggingface/hub
   (symlinks inside the cache are kept) and checked file by file (count and
   size). Nothing on the Mac changes.
2. Switch: only while the engine is idle, the Mac's cache folder is renamed
   to hub.local-<date> and replaced by a link to the SSD copy. The engine
   uses the SSD from its next start. Your Mac copy stays where it is.
3. Undo at any time: the link is removed and the Mac copy is put back.

When you are happy, you delete the hub.local-<date> folder yourself in
Finder to free the space; the app never deletes model files.
"""
import os
import shutil
import threading
import time
from datetime import datetime
from pathlib import Path

import psutil
from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field

from app.services import audit_log
from app.services.model_operations import authorize

router = APIRouter(prefix="/api/v1/system/storage", tags=["system"], dependencies=[Depends(authorize)])

SUBDIR = Path("Mac Local AI OS") / "huggingface" / "hub"
_job = {"state": "idle"}
_sizes = {}
_lock = threading.Lock()


def cache_dir():
    from app.services import model_hub
    return Path(model_hub.HF_CACHE)


def volumes_root():
    return Path(os.environ.get("LOCAL_AI_VOLUMES", "/Volumes"))


def volumes():
    root = volumes_root()
    out = []
    seen = set()
    parts = [p.mountpoint for p in psutil.disk_partitions(all=False)] + \
        ([str(p) for p in root.iterdir()] if root.is_dir() else [])
    for mp in parts:
        p = Path(mp)
        if mp in seen or p.parent != root or not p.is_dir() or not os.access(mp, os.W_OK):
            continue
        seen.add(mp)
        try:
            u = shutil.disk_usage(mp)
        except OSError:
            continue
        out.append({"name": p.name, "path": mp, "free_bytes": u.free, "total_bytes": u.total})
    return out


def tree_size(path):
    """(files, bytes) of real files under path, not following links."""
    files = size = 0
    for root, dirs, names in os.walk(path, followlinks=False):
        for n in names:
            fp = os.path.join(root, n)
            try:
                st = os.lstat(fp)
            except OSError:
                continue
            if not os.path.islink(fp):
                files += 1
                size += st.st_size
    return files, size


def measure(path):
    key = str(path)
    hit = _sizes.get(key)
    if hit and time.time() - hit[0] < 300:
        return hit[1]
    if not Path(path).exists():
        return None
    files, size = tree_size(path)
    _sizes[key] = (time.time(), {"files": files, "bytes": size})
    return _sizes[key][1]


def backups_of(cache):
    return sorted(str(p) for p in cache.parent.glob(cache.name + ".local-*") if p.is_dir() and not p.is_symlink())


def state():
    cache = cache_dir()
    link = cache.is_symlink()
    target = os.path.realpath(cache) if link else None
    missing = link and not os.path.isdir(target)
    return {"cache": str(cache), "on_ssd": link, "target": target, "target_missing": missing,
            "size": None if missing else measure(cache.resolve() if link else cache),
            "mac_copies": [{"path": b, "size": measure(b)} for b in backups_of(cache)],
            "volumes": volumes(), "job": dict(_job)}


def engine_idle():
    """True when Splash is not reading or writing an answer right now."""
    try:
        from app.main import app
        native = getattr(app.state, "native", None)
        m = ((native.snapshot().get("splash") or {}).get("data") or {}).get("metrics") or {} if native else {}
    except Exception:  # noqa: BLE001
        m = {}
    return not any((m.get(k) or 0) > 0 for k in ("splash_frontend_active", "splash_scheduler_prefilling",
                                                 "splash_scheduler_decoding"))


def _copy(src, dest):
    total = measure(src) or {"files": 0, "bytes": 0}
    done = {"bytes": 0}

    def copy2(s, d, *, follow_symlinks=True):
        shutil.copy2(s, d, follow_symlinks=follow_symlinks)
        done["bytes"] += os.lstat(s).st_size
        _job.update(copied_bytes=done["bytes"], total_bytes=total["bytes"])
        if _job.get("cancel"):
            raise InterruptedError("Cancelled")

    try:
        _job.update(state="copying", started=time.time(), copied_bytes=0, total_bytes=total["bytes"], error=None)
        dest.parent.mkdir(parents=True, exist_ok=True)
        if dest.exists():
            shutil.copytree(src, dest, symlinks=True, copy_function=copy2, dirs_exist_ok=True)
        else:
            shutil.copytree(src, dest, symlinks=True, copy_function=copy2)
        _job.update(state="verifying")
        a, b = tree_size(src), tree_size(dest)
        if a != b:
            raise RuntimeError(f"Check failed: Mac has {a[0]} files / {a[1]} bytes, SSD has {b[0]} / {b[1]}")
        _sizes.pop(str(dest), None)
        _job.update(state="copied", finished=time.time(), target=str(dest))
        audit_log.record("storage.models_copied", {"target": str(dest), "bytes": a[1]})
    except Exception as exc:  # noqa: BLE001
        _job.update(state="failed", error=str(exc)[:300], finished=time.time())


class CopyBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    volume: str = Field(min_length=1, max_length=500)


@router.get("")
async def get_state():
    import asyncio
    return await asyncio.to_thread(state)


@router.post("/copy")
async def copy_models(body: CopyBody):
    vol = Path(body.volume)
    if str(vol) not in {v["path"] for v in volumes()}:
        raise HTTPException(422, "Pick one of the external disks shown")
    cache = cache_dir()
    if cache.is_symlink():
        raise HTTPException(409, "Models already run from an external disk. Undo first to move them elsewhere.")
    if not cache.is_dir():
        raise HTTPException(404, "No downloaded models found on this Mac")
    need = (measure(cache) or {}).get("bytes", 0)
    if shutil.disk_usage(vol).free < need * 1.05:
        raise HTTPException(422, "Not enough free space on that disk")
    with _lock:
        if _job.get("state") in ("copying", "verifying"):
            raise HTTPException(409, "A copy is already running")
        _job.clear()
        _job.update(state="copying", volume=str(vol))
    dest = vol / SUBDIR
    threading.Thread(target=_copy, args=(cache, dest), daemon=True).start()
    audit_log.record("storage.models_copy_started", {"volume": str(vol)})
    return dict(_job)


@router.post("/cancel")
async def cancel():
    if _job.get("state") in ("copying",):
        _job["cancel"] = True
    return dict(_job)


@router.post("/switch")
async def switch(request: Request):
    cache = cache_dir()
    target = _job.get("target")
    if _job.get("state") != "copied" or not target or not Path(target).is_dir():
        raise HTTPException(409, "Copy the models to the SSD first")
    if cache.is_symlink():
        raise HTTPException(409, "Models already run from an external disk")
    if not engine_idle():
        raise HTTPException(409, "The engine is answering right now. Try again when it is idle.")
    a, b = tree_size(cache), tree_size(target)
    if a != b:
        raise HTTPException(409, "The Mac models changed since the copy (a download?). Copy again first.")
    backup = cache.with_name(f"{cache.name}.local-{datetime.now():%Y%m%d-%H%M%S}")
    os.rename(cache, backup)
    try:
        os.symlink(target, cache)
    except OSError:
        os.rename(backup, cache)
        raise
    _job.update(state="switched", backup=str(backup))
    audit_log.record("storage.models_switched", {"target": target, "mac_copy": str(backup)})
    return {"ok": True, "mac_copy": str(backup), "target": target}


@router.post("/undo")
async def undo():
    cache = cache_dir()
    if not cache.is_symlink():
        raise HTTPException(409, "Models already run from this Mac")
    copies = backups_of(cache)
    if not copies:
        raise HTTPException(409, "The Mac copy is gone (you deleted it). Copy the models back from the SSD in Finder.")
    if not engine_idle():
        raise HTTPException(409, "The engine is answering right now. Try again when it is idle.")
    target = os.path.realpath(cache)
    cache.unlink()                 # removes only the link, never files
    os.rename(copies[-1], cache)
    _job.clear()
    _job.update(state="idle")
    audit_log.record("storage.models_back_on_mac", {"from": target})
    return {"ok": True}
