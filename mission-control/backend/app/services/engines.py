"""My Local Models for every engine: the local engines connected here (Splash,
Ollama, LM Studio, oMLX, llama.cpp ...), their models and what is loaded now.
Ollama models can also be pulled, loaded, unloaded and deleted from the app
through Ollama's own API. Everything stays on this Mac / LAN.
"""
import asyncio
import json
import re
import time
import uuid
from urllib.parse import urlparse

import httpx
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict, Field

from app.core import config
from app.services.model_operations import authorize

router = APIRouter(prefix="/api/v1/engines", tags=["engines"], dependencies=[Depends(authorize)])
TRANSPORT = None   # tests swap in a mock transport
MODEL_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:/@+-]{0,199}$")
KIND_NAMES = {"ollama": "Ollama", "lmstudio": "LM Studio", "openai_compatible": "Local AI server",
              "splash": "Splash", "omlx": "oMLX", "llamacpp": "llama.cpp server", "vllm": "vLLM"}
jobs = {}


def client(timeout=8.0):
    return httpx.AsyncClient(timeout=httpx.Timeout(timeout, connect=2.0), trust_env=False,
                             follow_redirects=False, transport=TRANSPORT)


def root(url):
    """http://host:port of an API URL such as http://host:port/v1."""
    p = urlparse(url)
    return f"{p.scheme}://{p.netloc}"


def local_engines():
    from app.services import connections
    out = []
    for c in connections.load():
        if c.get("local") and c.get("enabled", True):
            out.append({"id": "conn:" + c["id"], "name": c["name"], "type": c["type"],
                        "base_url": c["base_url"], "default_model": c.get("default_model"),
                        "secret_ref": c.get("secret_ref")})
    return out


def find(engine_id):
    e = next((x for x in local_engines() if x["id"] == engine_id), None)
    if e is None:
        raise HTTPException(404, "Unknown local engine")
    return e


def _key(e):
    if not e.get("secret_ref"):
        return {}
    from app.services import vault
    try:
        return {"Authorization": "Bearer " + vault.get_secret(e["secret_ref"])}
    except Exception:  # noqa: BLE001
        return {}


def _gb(n):
    return round(n / 1e9, 1) if isinstance(n, (int, float)) and n else None


async def describe(c, e):
    """Kind, reachability, models (with size/loaded where the engine says)."""
    base = root(e["base_url"])
    out = {**{k: e[k] for k in ("id", "name", "base_url", "default_model")}, "kind": e["type"],
           "reachable": False, "models": [], "can_manage": False}
    try:
        if e["type"] == "ollama":
            tags, ps = await asyncio.gather(c.get(base + "/api/tags"), c.get(base + "/api/ps"))
            tags.raise_for_status()
            loaded = {m.get("name"): m for m in (ps.json().get("models") or [])} if ps.status_code == 200 else {}
            for m in tags.json().get("models") or []:
                d = m.get("details") or {}
                ld = loaded.get(m.get("name"))
                out["models"].append({
                    "id": m.get("name"), "size_gb": _gb(m.get("size")), "params": d.get("parameter_size"),
                    "quant": d.get("quantization_level"), "family": d.get("family"),
                    "loaded": ld is not None, "vram_gb": _gb((ld or {}).get("size_vram")),
                    "modified": m.get("modified_at")})
            out.update(reachable=True, kind="ollama", can_manage=True)
            return out
        if e["type"] == "lmstudio":
            r = await c.get(base + "/api/v0/models", headers=_key(e))
            if r.status_code == 200:
                for m in r.json().get("data") or []:
                    if m.get("type") in ("embeddings",):
                        continue
                    out["models"].append({"id": m.get("id"), "loaded": m.get("state") == "loaded",
                                          "quant": m.get("quantization"), "params": None,
                                          "family": m.get("arch"), "size_gb": None,
                                          "context": m.get("max_context_length")})
                out.update(reachable=True, kind="lmstudio")
                return out
        r = await c.get(e["base_url"].rstrip("/") + "/models", headers=_key(e))
        r.raise_for_status()
        out["models"] = [{"id": m.get("id"), "loaded": None} for m in r.json().get("data") or [] if m.get("id")]
        out["reachable"] = True
        if e["type"] == "openai_compatible":
            admin = await c.get(base + "/admin")
            if admin.status_code == 200 and "omlx" in admin.text[:20000].lower():
                out["kind"] = "omlx"
    except (httpx.HTTPError, ValueError, AttributeError) as exc:
        out["error"] = type(exc).__name__
    return out


@router.get("")
async def list_engines():
    from app.system.setup import agents_engine
    from app.services.model_manager import MANAGER, PROFILES
    engines = local_engines()
    async with client(4.0) as c:
        described = await asyncio.gather(*[describe(c, e) for e in engines])
    for d in described:
        d["kind_name"] = KIND_NAMES.get(d["kind"], d["kind"])
    profiles = list(PROFILES.glob("*.sh")) if PROFILES.is_dir() else []
    return {"engines": described, "agents_engine": agents_engine(),
            "splash": {"url": config.SPLASH_URL, "profiles": len(profiles),
                       "manager": MANAGER.is_file()},
            "jobs": [public(j) for j in jobs.values()][-20:]}


class ModelBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    model: str = Field(pattern=MODEL_RE.pattern)


def _ollama(engine_id):
    e = find(engine_id)
    if e["type"] != "ollama":
        raise HTTPException(409, "Only Ollama models can be managed here; use the engine's own app")
    return e, root(e["base_url"])


def public(j):
    return {k: j[k] for k in ("id", "engine", "model", "status", "detail", "completed", "total", "started", "error")}


async def _pull(job, base):
    try:
        async with client(None) as c:
            async with c.stream("POST", base + "/api/pull", json={"model": job["model"], "stream": True}) as r:
                if r.status_code != 200:
                    raise RuntimeError(f"Ollama answered {r.status_code}")
                async for line in r.aiter_lines():
                    if not line.strip():
                        continue
                    try:
                        ev = json.loads(line)
                    except ValueError:
                        continue
                    if ev.get("error"):
                        raise RuntimeError(ev["error"])
                    job["detail"] = ev.get("status") or job["detail"]
                    if ev.get("total"):
                        job["total"], job["completed"] = ev["total"], ev.get("completed") or 0
                    if job["status"] == "cancelled":
                        return
        job["status"] = "done"
    except asyncio.CancelledError:
        job["status"] = "cancelled"
    except Exception as exc:  # noqa: BLE001
        job.update(status="failed", error=str(exc)[:300])


@router.post("/{engine_id}/pull", status_code=201)
async def pull(engine_id: str, body: ModelBody):
    from app.services import audit_log
    e, base = _ollama(engine_id)
    if any(j["status"] == "running" and j["model"] == body.model for j in jobs.values()):
        raise HTTPException(409, "This model is already downloading")
    job = {"id": uuid.uuid4().hex[:12], "engine": engine_id, "model": body.model, "status": "running",
           "detail": "starting", "completed": 0, "total": 0, "started": time.time(), "error": None}
    jobs[job["id"]] = job
    job["task"] = asyncio.create_task(_pull(job, base))
    audit_log.record("engine.pull", {"engine": engine_id, "model": body.model})
    return public(job)


@router.post("/jobs/{job_id}/cancel")
async def cancel(job_id: str):
    j = jobs.get(job_id)
    if j is None:
        raise HTTPException(404, "Unknown download")
    if j["status"] == "running":
        j["status"] = "cancelled"
        j["task"].cancel()
    return public(j)


@router.post("/{engine_id}/load")
async def load(engine_id: str, body: ModelBody):
    e, base = _ollama(engine_id)
    async with client(300.0) as c:
        r = await c.post(base + "/api/generate", json={"model": body.model, "keep_alive": "30m", "prompt": ""})
    if r.status_code != 200:
        raise HTTPException(502, f"Ollama could not load it ({r.status_code})")
    return {"ok": True}


@router.post("/{engine_id}/unload")
async def unload(engine_id: str, body: ModelBody):
    e, base = _ollama(engine_id)
    async with client(30.0) as c:
        r = await c.post(base + "/api/generate", json={"model": body.model, "keep_alive": 0, "prompt": ""})
    if r.status_code != 200:
        raise HTTPException(502, f"Ollama could not unload it ({r.status_code})")
    return {"ok": True}


@router.post("/{engine_id}/delete")
async def delete(engine_id: str, body: ModelBody):
    """Deletes an Ollama model only when you ask for it (button + confirm)."""
    from app.services import audit_log
    e, base = _ollama(engine_id)
    async with client(30.0) as c:
        r = await c.request("DELETE", base + "/api/delete", json={"model": body.model})
    if r.status_code != 200:
        raise HTTPException(502, f"Ollama could not delete it ({r.status_code})")
    audit_log.record("engine.delete_model", {"engine": engine_id, "model": body.model})
    return {"ok": True}


class AgentsBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    engine: str = Field(max_length=80)
    model: str | None = Field(default=None, max_length=200)


@router.post("/agents")
async def use_for_agents(body: AgentsBody):
    from app.services import audit_log
    from app.system.setup import set_agents_engine
    if body.engine != "splash":
        find(body.engine)
    set_agents_engine(body.engine, body.model if body.engine != "splash" else None)
    audit_log.record("engine.agents", {"engine": body.engine, "model": body.model})
    return {"agents_engine": body.engine}
