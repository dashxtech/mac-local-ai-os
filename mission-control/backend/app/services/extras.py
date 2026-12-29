"""Add-ons: everything optional, in one place, to install and to remove.

The installer shows this list with the recommended ones ticked and installs
them right after the app starts (laios extras install ...); Settings › Add-ons
shows the same list later. Each item says what it is for, how much it downloads,
its licence, whether this Mac can use it and whether it is already there.
Nothing is downloaded without being chosen, and nothing is removed unless the
user clicks Remove (the app never deletes models on its own).
"""
import asyncio
import os
import sys
import time

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field

from app.services import audit_log

QUEUE = {"running": False, "current": None, "done": [], "failed": {}, "started": None, "finished": None, "ids": []}
_jobs = set()


def _job_state(job):
    return {"running": job.get("state") == "running", "step": job.get("step"),
            "error": job.get("error") if job.get("state") == "failed" else None}


def _folder_bytes(path):
    total = 0
    try:
        for root, _dirs, files in os.walk(path):
            for f in files:
                try:
                    total += os.stat(os.path.join(root, f)).st_size     # blobs, not the symlinks
                except OSError:
                    pass
    except OSError:
        return None
    return total or None


def _disk(*repos):
    from app.services import voice
    sizes = [_folder_bytes(voice.hf_folder(r)) for r in repos if r]
    sizes = [x for x in sizes if x]
    return sum(sizes) if sizes else None


def _tts_job_for(words):
    """The voices share one install job: show it only on the item it is about."""
    from app.services import voice
    job = voice.TTS_JOB
    step = (job.get("step") or "") + " " + (job.get("error") or "")
    if job.get("state") in ("running", "failed") and any(w in step for w in words):
        return _job_state(job)
    return {"running": False, "step": None, "error": None}


def _voice_input():
    from app.services import voice
    st = voice.status()
    return {"installed": st["ready"], "supported": st["supported"], **_job_state(st["job"]),
            "disk_bytes": _disk(st["model"]) if st["ready"] else None}


def _natural_voice():
    from app.services import voice
    ns = voice.natural_status()
    ok = ns["installed"] and (voice.TTS_ENGINE is not None or voice.model_downloaded(voice.KOKORO))
    job = ns["job"]
    words = ("separate Python", "voice engine (", "pronunciation", "English voice", "Natural voices", "mlx-audio failed")
    st = _job_state(job) if job.get("state") == "running" and not ok else _tts_job_for(words)
    return {"installed": ok, "supported": ns["supported"], **st,
            "detail": "Read aloud and Talk answers. English voice: Kokoro (11 voices).",
            "disk_bytes": _disk(voice.KOKORO) if ok else None}


def _omnivoice():
    from app.services import voice
    ok = voice.TTS_ENGINE is not None or voice.model_downloaded(voice.OMNIVOICE)
    ns = voice.natural_status()
    chosen = [ns["languages"][c]["label"].split(" (")[0] for c, v in ns["languages"].items() if v["chosen"] and c != "en"]
    return {"installed": ok, "supported": ns["supported"], **_tts_job_for(("OmniVoice",)),
            "detail": ("Your languages: " + ", ".join(chosen)) if chosen else None,
            "disk_bytes": _disk(voice.OMNIVOICE) if ok else None}


def _higgs():
    from app.services import voice
    ns = voice.natural_status()
    h = ns["higgs"]
    ok = bool(h["downloaded"] and h["licensed"])
    return {"installed": ok, "supported": ns["supported"], **_tts_job_for(("Higgs",)),
            "accepted": h["licensed"], "in_use": ns["multi_engine"] == "higgs" or ns["en_engine"] == "higgs",
            "disk_bytes": _disk(voice.HIGGS) if h["downloaded"] else None}


def _matcha():
    from app.services import voice
    ns = voice.natural_status()
    m = ns["matcha"]
    return {"installed": bool(m["downloaded"]), "supported": ns["supported"], **_tts_job_for(("Matcha",)),
            "in_use": ns["multi_engine"] == "matcha",
            "detail": "Voices: " + ", ".join(m["voices"].values()) + ". Other languages keep OmniVoice.",
            "disk_bytes": _disk(voice.MATCHA) if m["downloaded"] else None}


def _helper():
    from app.services import helper_model
    st = helper_model.status()
    label = helper_model.CATALOG[st["model"]]["label"]
    return {"installed": st["installed"], "supported": st["supported"], **_job_state(st["job"]),
            "detail": f"Model: {label}" + ("" if st["enabled"] or not st["installed"] else " (switched off)"),
            "disk_bytes": _disk(st["repo"]) if st["repo"] else None}


def _embedder():
    from app.knowledge import embed
    from app.services import embedder
    return {"installed": embedder.installed(), "supported": embedder.supported(), **_job_state(embedder.JOB),
            "in_use": embed.settings()["provider"] == embedder.ID,
            "needs": None if embedder.supported() else "It needs a Mac with Apple silicon.",
            "disk_bytes": _disk(embedder.REPO)}


async def _sandbox():
    from app.agents import vm
    st = await vm.status(True)
    ok = st["installed"] and st["service"] and st["image_ready"]
    inst = vm.INSTALL
    running = bool(inst["running"] or st["pull"]["running"])
    step = inst["step"] if inst["running"] else ("Downloading the Linux image" if st["pull"]["running"] else None)
    out = {"installed": ok, "supported": st["installed"] or vm.can_install(), "running": running,
           "step": step, "error": inst["error"] or st["pull"]["error"]}
    if not st["installed"] and not vm.can_install():
        out["needs"] = "The Linux sandbox needs a Mac with Apple silicon."
    elif not st["installed"]:
        out["detail"] = ("Installs Apple's free container tool from Apple's GitHub. "
                         "macOS asks for your password once.")
    return out


def _browser():
    from app.agents import browser
    found = browser.find_browser()
    return {"installed": bool(found), "supported": True, "running": False, "step": None, "error": None,
            "needs": None if found else "Install Google Chrome (or Chromium, Edge, Brave): https://www.google.com/chrome/"}


ITEMS = [
    {"id": "voice_input", "group": "Voice", "title": "Voice input (Whisper)",
     "about": "Talk to the app and dictate in Hub, Ask AI and Talk. Speech recognition runs on this Mac.",
     "size": "about 1.7 GB", "license": "MIT", "license_url": "https://github.com/openai/whisper/blob/main/LICENSE",
     "recommended": True, "removable": True, "state": _voice_input},
    {"id": "natural_voice", "group": "Voice", "title": "Natural voices (engine + English, Kokoro)",
     "about": "Human-sounding read aloud and Talk answers. Needed by all the voices below.",
     "size": "about 0.9 GB", "license": "Apache-2.0", "license_url": "https://huggingface.co/hexgrad/Kokoro-82M",
     "recommended": True, "removable": True, "state": _natural_voice},
    {"id": "omnivoice", "group": "Voice", "title": "OmniVoice (Polish and 20+ languages)",
     "about": "The default voice for every language other than English. Free to use.",
     "size": "about 2 GB", "license": "Apache-2.0", "license_url": "https://huggingface.co/k2-fsa/OmniVoice",
     "recommended": True, "removable": True, "requires": "natural_voice", "state": _omnivoice},
    {"id": "matcha", "group": "Voice", "title": "Matcha-TTS PL (fast Polish voice)",
     "about": "Made only for Polish: the first words come in about a tenth of a second. A woman's and a man's voice.",
     "size": "about 0.5 GB", "license": "CC BY-SA 4.0", "license_url": "https://huggingface.co/machinekind/Matcha-TTS-PL-Edge-v2",
     "recommended": False, "removable": True, "requires": "natural_voice", "state": _matcha},
    {"id": "higgs", "group": "Voice", "title": "Higgs TTS 3 (most natural voice)",
     "about": "Very natural and expressive in 100+ languages. Needs about 9 GB of memory while it speaks.",
     "size": "about 9.3 GB", "license": "Research and non-commercial only",
     "license_url": "https://huggingface.co/bosonai/higgs-tts-3-4b", "accept": True,
     "accept_text": "I accept Boson AI's research and non-commercial licence (commercial use needs a licence from Boson AI).",
     "recommended": False, "removable": True, "requires": "natural_voice", "state": _higgs},
    {"id": "embedder", "group": "Assistant", "title": "Search by meaning (bge-m3)",
     "about": "Brain / Knowledge finds text by meaning, not only by the same words, in many languages. "
              "Works with every chat engine, also Splash.",
     "size": "about 1.2 GB", "license": "MIT", "license_url": "https://huggingface.co/BAAI/bge-m3",
     "recommended": True, "removable": True, "state": _embedder},
    {"id": "helper", "group": "Assistant", "title": "Helper model (Qwen3, small)",
     "about": "A small local model for background work: memory, search questions, titles and privacy checks, "
              "so the big model stays free for you.",
     "size": "about 2.3 GB (1 GB on Macs with 16 GB)", "license": "Apache-2.0",
     "license_url": "https://huggingface.co/Qwen/Qwen3-4B-Instruct-2507",
     "recommended": False, "removable": True, "state": _helper},
    {"id": "sandbox", "group": "Agents", "title": "Linux sandbox for agents",
     "about": "Agents run commands in a small Linux virtual machine instead of on your Mac.",
     "size": "about 0.3 GB", "license": "Apache-2.0", "license_url": "https://github.com/apple/container",
     "recommended": True, "removable": False, "state": _sandbox},
    {"id": "browser", "group": "Agents", "title": "Browser for agents",
     "about": "Agents read JavaScript pages with the Chrome already on this Mac. Nothing to download when Chrome is there.",
     "size": "nothing extra", "recommended": True, "removable": False, "state": _browser},
]
BY_ID = {i["id"]: i for i in ITEMS}


async def state_of(item):
    fn = item["state"]
    try:
        st = await fn() if asyncio.iscoroutinefunction(fn) else await asyncio.to_thread(fn)
    except Exception as exc:  # noqa: BLE001 - one broken check must not hide the list
        st = {"installed": False, "supported": False, "running": False, "step": None, "error": str(exc)[:200]}
    return {k: v for k, v in item.items() if k != "state"} | st


async def listing():
    items = [await state_of(i) for i in ITEMS]
    return {"items": items, "queue": dict(QUEUE), "platform": sys.platform}


async def _start(item_id):
    from app.services import voice
    loop = asyncio.get_running_loop()
    tts_free = voice.TTS_JOB.get("state") != "running"
    if item_id == "voice_input":
        if voice.JOB.get("state") != "running":
            loop.run_in_executor(None, voice._install_sync, voice.settings()["model"])
    elif item_id == "natural_voice" and tts_free:
        loop.run_in_executor(None, voice._tts_install_sync, voice.settings()["languages"])
    elif item_id == "omnivoice" and tts_free:
        loop.run_in_executor(None, voice._omnivoice_install_sync)
    elif item_id == "matcha" and tts_free:
        loop.run_in_executor(None, voice._matcha_install_sync)
    elif item_id == "higgs" and tts_free:
        loop.run_in_executor(None, voice._higgs_install_sync)
    elif item_id == "helper":
        from app.services import helper_model
        if helper_model.JOB.get("state") != "running":
            loop.run_in_executor(None, helper_model._install_sync, helper_model.settings()["model"])
    elif item_id == "embedder":
        from app.services import embedder
        embedder.start_install()
    elif item_id == "sandbox":
        from app.agents import vm
        if vm.cli():
            await vm.prepare()
        elif not vm.INSTALL["running"]:
            vm.INSTALL_TASK = asyncio.create_task(vm.install_tool())
            await asyncio.sleep(0.2)
        return
    else:
        return
    await asyncio.sleep(1)


def with_requirements(ids):
    """Natural voices first when a voice needs them and they are not ticked."""
    out = []
    for i in ids:
        need = BY_ID.get(i, {}).get("requires")
        if need and need not in out:
            out.append(need)
        if i not in out:
            out.append(i)
    return out


async def run_queue(ids, poll=3.0, limit=3 * 3600):
    """Install the chosen items one after another (big downloads do not compete)."""
    QUEUE.update(running=True, done=[], failed={}, started=time.time(), finished=None, ids=list(ids))
    try:
        for item_id in ids:
            item = BY_ID[item_id]
            st = await state_of(item)
            if st["installed"]:
                QUEUE["done"].append(item_id)
                continue
            if not st["supported"]:
                QUEUE["failed"][item_id] = st.get("needs") or "This Mac cannot use it"
                continue
            need = item.get("requires")
            if need and need in QUEUE["failed"]:
                QUEUE["failed"][item_id] = f"Needs {BY_ID[need]['title']} first"
                continue
            QUEUE["current"] = item_id
            await _start(item_id)
            deadline = time.monotonic() + limit
            while time.monotonic() < deadline:
                st = await state_of(item)
                if not st["running"]:
                    break
                await asyncio.sleep(poll)
            st = await state_of(item)
            if st["installed"]:
                QUEUE["done"].append(item_id)
            else:
                QUEUE["failed"][item_id] = st.get("error") or "Did not finish"
    finally:
        QUEUE.update(running=False, current=None, finished=time.time())
        audit_log.record("extras.installed", {"done": QUEUE["done"], "failed": list(QUEUE["failed"])})


def remove(item_id):
    """Remove one add-on's downloaded files. Only on the user's click."""
    from app.services import voice
    s = voice.settings()
    if item_id == "voice_input":
        voice.unload_whisper()
        removed = voice.remove_model(s["model"])
    elif item_id == "natural_voice":
        removed = voice.remove_model(voice.KOKORO)
        if s["en_engine"] == "kokoro":
            voice.WORKER.kill()
    elif item_id == "omnivoice":
        removed = voice.remove_model(voice.OMNIVOICE)
        if s["en_engine"] == "omnivoice":
            voice.save_settings({"en_engine": "kokoro"})
    elif item_id == "higgs":
        removed = voice.remove_model(voice.HIGGS)
        changes = {}
        if s["multi_engine"] == "higgs":
            changes["multi_engine"] = "omnivoice"
        if s["en_engine"] == "higgs":
            changes["en_engine"] = "kokoro"
        if changes:
            voice.save_settings(changes)
    elif item_id == "matcha":
        removed = voice.remove_model(voice.MATCHA)
        if s["multi_engine"] == "matcha":
            voice.save_settings({"multi_engine": "omnivoice"})
    elif item_id == "helper":
        from app.services import helper_model
        repo = helper_model.settings()["repo"]
        helper_model.stop()
        removed = voice.remove_model(repo) if repo else False
        helper_model.save_settings({"repo": None, "enabled": False})
    elif item_id == "embedder":
        from app.services import embedder
        removed = embedder.remove()
    else:
        raise HTTPException(422, "This add-on cannot be removed here")
    return removed


# ---- API ------------------------------------------------------------------------------------

def _authorize(request: Request):
    from app.services.model_operations import authorize
    return authorize(request)


def _admin(request: Request):
    if (getattr(request.state, "principal", None) or {}).get("role", "admin") != "admin":
        raise HTTPException(403, "Only an admin can install or remove add-ons")


router = APIRouter(prefix="/api/v1/extras", tags=["extras"], dependencies=[Depends(_authorize)])


@router.get("")
async def get_extras():
    return await listing()


class InstallBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    ids: list[str] = Field(min_length=1, max_length=12)
    accept: list[str] = Field(default_factory=list, max_length=12)


@router.post("/install")
async def install(body: InstallBody, request: Request):
    _admin(request)
    ids = [i["id"] for i in ITEMS if i["recommended"]] if body.ids == ["recommended"] \
        else [i for i in body.ids if i in BY_ID]
    if not ids:
        raise HTTPException(422, "Unknown add-ons: " + ", ".join(body.ids))
    if QUEUE["running"]:
        raise HTTPException(409, "An installation is already running")
    from app.services import voice
    for i in ids:
        if BY_ID[i].get("accept") and i not in body.accept:
            if i == "higgs" and voice.settings()["higgs_license"]:
                continue
            raise HTTPException(422, f"{BY_ID[i]['title']} can only be installed after accepting its licence")
    if "higgs" in ids and not voice.settings()["higgs_license"]:
        voice.save_settings({"higgs_license": time.strftime("%Y-%m-%dT%H:%M:%S%z")})
        audit_log.record("voice.higgs_license", {"license": voice.HIGGS_INFO["license"]})
    ids = with_requirements(ids)
    job = asyncio.create_task(run_queue(ids))
    _jobs.add(job)
    job.add_done_callback(_jobs.discard)
    await asyncio.sleep(0.05)
    return await listing()


class RemoveBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: str = Field(max_length=40)


@router.post("/remove")
async def remove_addon(body: RemoveBody, request: Request):
    _admin(request)
    item = BY_ID.get(body.id)
    if not item or not item.get("removable"):
        raise HTTPException(422, "This add-on cannot be removed here")
    st = await state_of(item)
    from app.services import voice
    if QUEUE["running"] or st["running"] or (item["group"] == "Voice" and voice.TTS_JOB.get("state") == "running"):
        raise HTTPException(409, "Wait until the installation finishes")
    removed = await asyncio.to_thread(remove, body.id)
    audit_log.record("extras.removed", {"id": body.id, "removed": removed})
    return await listing()
