"""First-run setup: find the AI engines already running on this Mac (Splash,
Ollama, LM Studio, oMLX, llama.cpp, mlx-lm ...), connect them with one click
and pick the engine the built-in agents use. Only loopback and the Splash
address are probed, with short timeouts; nothing leaves the Mac.
"""
import asyncio
import json
import time
from datetime import datetime, timezone
from urllib.parse import urlparse

import httpx
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict, Field

from app.core import config
from app.core.config import DATA_DIR
from app.services.model_operations import authorize

router = APIRouter(prefix="/api/v1/setup", tags=["setup"], dependencies=[Depends(authorize)])
FILE = DATA_DIR / "setup.json"

# (port, the engine that usually listens there)
PORTS = [(11434, "ollama"), (1234, "lmstudio"), (8000, None), (8080, None), (10240, None),
         (1337, "jan"), (5001, None), (8081, None), (8001, None)]
NAMES = {"splash": "Splash", "ollama": "Ollama", "lmstudio": "LM Studio", "omlx": "oMLX",
         "llamacpp": "llama.cpp server", "jan": "Jan", "vllm": "vLLM", "mlx": "MLX server",
         "openai_compatible": "Local AI server"}
INSTALL = [
    {"id": "ollama", "name": "Ollama", "text": "Easiest start. Runs GGUF models, pulls them with one command.",
     "command": "brew install ollama && brew services start ollama", "url": "https://ollama.com/download/mac"},
    {"id": "lmstudio", "name": "LM Studio", "text": "App with a model browser; supports MLX models. Turn on its local server.",
     "command": "brew install --cask lm-studio", "url": "https://lmstudio.ai"},
    {"id": "omlx", "name": "oMLX", "text": "Fast MLX server for Apple silicon with its own dashboard.",
     "command": "brew tap jundot/omlx https://github.com/jundot/omlx && brew install jundot/omlx/omlx && omlx start",
     "url": "https://github.com/jundot/omlx"},
]
# Starter models per engine by memory live in engine_install (data/model-catalog.json
# can override them). The setup window keeps showing the Ollama one here.
from app.services.engine_install import CATALOG as ENGINE_CATALOG  # noqa: E402

CATALOG = ENGINE_CATALOG["ollama"]


def recommend(memory_gb, engine="ollama"):
    from app.services import engine_install
    return engine_install.recommend(engine, memory_gb)


_last = {"at": 0.0, "engines": []}
TRANSPORT = None    # tests swap in a mock transport


def now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def state():
    try:
        return json.loads(FILE.read_text())
    except (OSError, ValueError):
        return {}


def save_state(data):
    FILE.parent.mkdir(parents=True, exist_ok=True)
    FILE.write_text(json.dumps({**state(), **data}, indent=1))


async def _get(client, url, **kw):
    try:
        return await client.get(url, **kw)
    except (httpx.HTTPError, OSError):
        return None


def _json(r):
    try:
        return r.json() if r is not None else None
    except ValueError:
        return None


async def identify(client, base, hint=None, key=None):
    """What answers at base (http://host:port)? None when nothing does or it
    is not an AI engine (e.g. Open WebUI)."""
    headers = {"Authorization": f"Bearer {key}"} if key else {}
    tags, models = await asyncio.gather(_get(client, base + "/api/tags"),
                                        _get(client, base + "/v1/models", headers=headers))
    if tags is None and models is None:
        return None
    t = _json(tags) if tags is not None and tags.status_code == 200 else None
    if isinstance(t, dict) and isinstance(t.get("models"), list):
        return {"kind": "ollama", "base_url": base, "api": base + "/v1", "status": "ok",
                "models": [m.get("name") or m.get("model") for m in t["models"] if isinstance(m, dict)][:200]}
    m = _json(models) if models is not None else None
    if models is None or models.status_code in (404, 405) or (models.status_code == 200 and not isinstance(m, dict)):
        return None     # not an OpenAI compatible engine (Open WebUI answers HTML or 404 here)
    out = {"base_url": base, "api": base + "/v1", "models": [], "status": "ok"}
    if models.status_code in (401, 403):
        out["status"] = "needs_key"
    elif models.status_code == 200:
        out["models"] = [x.get("id") for x in (m.get("data") or []) if isinstance(x, dict) and x.get("id")][:200]
    else:
        return None
    kind = hint
    if kind is None:
        admin, props, metrics, v0 = await asyncio.gather(
            _get(client, base + "/admin"), _get(client, base + "/props"),
            _get(client, base + "/metrics"), _get(client, base + "/api/v0/models"))
        if metrics is not None and metrics.status_code == 200 and "splash_" in metrics.text[:200000]:
            kind = "splash"
        elif admin is not None and admin.status_code == 200 and "omlx" in admin.text[:20000].lower():
            kind = "omlx"
        elif v0 is not None and v0.status_code == 200 and isinstance(_json(v0), dict):
            kind = "lmstudio"
        elif props is not None and props.status_code == 200 and isinstance(_json(props), dict) \
                and "default_generation_settings" in (_json(props) or {}):
            kind = "llamacpp"
        elif metrics is not None and metrics.status_code == 200 and "vllm:" in metrics.text[:200000]:
            kind = "vllm"
        else:
            kind = "openai_compatible"
    out["kind"] = kind
    return out


def _same(a, b):
    pa, pb = urlparse(a), urlparse(b)
    loop = {"127.0.0.1", "localhost", "::1"}
    ha = "127.0.0.1" if pa.hostname in loop else pa.hostname
    hb = "127.0.0.1" if pb.hostname in loop else pb.hostname
    return ha == hb and (pa.port or 80) == (pb.port or 80)


async def detect():
    from app.providers.splash import KEY_FILE
    from app.services import connections
    try:
        splash_key = KEY_FILE.read_text().strip()
    except OSError:
        splash_key = ""
    bases = [(f"http://127.0.0.1:{p}", hint) for p, hint in PORTS]
    splash_url = config.SPLASH_URL.rstrip("/")
    if not any(_same(splash_url, b) for b, _ in bases):
        bases.insert(0, (splash_url, None))
    async with httpx.AsyncClient(timeout=httpx.Timeout(1.5), trust_env=False, follow_redirects=False,
                                 transport=TRANSPORT) as client:
        found = await asyncio.gather(*[identify(client, b, h, splash_key if _same(b, splash_url) else None)
                                       for b, h in bases])
    conns = connections.load()
    out = []
    for e in found:
        if not e:
            continue
        if _same(e["base_url"], splash_url) and e["kind"] in ("splash", "openai_compatible") and splash_key:
            e["kind"] = "splash"
        e["name"] = NAMES.get(e["kind"], "Local AI server")
        if e["kind"] == "splash":
            e["connected"] = "splash" if _same(e["base_url"], splash_url) else None
        else:
            c = next((c for c in conns if _same(c["base_url"], e["api"]) or _same(c["base_url"], e["base_url"])), None)
            e["connected"] = "conn:" + c["id"] if c else None
        e["id"] = f"{e['kind']}@{urlparse(e['base_url']).port}"
        out.append(e)
    _last.update(at=time.time(), engines=out)
    return out


def agents_engine():
    """Which engine most built-in agents use now."""
    from app.agents import store
    counts = {}
    for a in store.list_agents():
        counts[a.get("provider") or "splash"] = counts.get(a.get("provider") or "splash", 0) + 1
    return max(counts, key=counts.get) if counts else "splash"


@router.get("")
async def get_setup():
    from app.providers.cli import CLI_PROVIDERS
    from app.services.system import system_info
    engines = await detect()
    info = system_info()
    clis = []
    for p in CLI_PROVIDERS.values():
        try:
            ok = bool(p.available())
        except Exception:  # noqa: BLE001
            ok = False
        clis.append({"id": p.id, "name": p.name, "installed": ok})
    s = state()
    return {"done": bool(s.get("done_at")), "done_at": s.get("done_at"),
            "machine": {"name": info["machine_name"], "chip": info["chip"],
                        "memory_gb": round(info["memory_total_bytes"] / 2**30),
                        "apple_silicon": info["architecture"] == "arm64"},
            "engines": engines, "install": INSTALL, "clis": clis,
            "recommended": recommend(info["memory_total_bytes"] / 2**30),
            "agents_engine": agents_engine()}


class ConnectBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: str = Field(max_length=80)
    model: str | None = Field(default=None, max_length=300)
    use_for_agents: bool = False


@router.post("/connect")
async def connect(body: ConnectBody):
    from app.services import audit_log, connections
    engines = _last["engines"] if time.time() - _last["at"] < 300 else await detect()
    e = next((x for x in engines if x["id"] == body.id), None) or \
        next((x for x in await detect() if x["id"] == body.id), None)
    if e is None:
        raise HTTPException(404, "That engine is not running any more. Start it and search again.")
    if e["status"] == "needs_key" and e["kind"] != "splash":
        raise HTTPException(409, f"{e['name']} needs an API key. Add it under Connections.")
    from app.knowledge.embed_engines import looks_like_embedding
    chat = [m for m in e["models"] if not looks_like_embedding(m)]    # an embedding model cannot chat
    model = body.model or (chat[0] if chat else None)
    provider = e["connected"]
    if provider is None and e["kind"] == "splash":
        raise HTTPException(409, "Splash runs at another address than the one in your settings.")
    if provider is None:
        ctype = {"ollama": "ollama", "lmstudio": "lmstudio"}.get(e["kind"], "openai_compatible")
        created = await connections.create_connection(connections.ConnectionBody(
            name=e["name"], type=ctype, base_url=e["api"], local=True,
            default_model=model, notes="Found by first-run setup"))
        provider = created["provider"]
    if body.use_for_agents:
        set_agents_engine(provider, model if provider != "splash" else None)
    audit_log.record("setup.connect", {"engine": e["kind"], "provider": provider,
                                       "agents": body.use_for_agents})
    return {"provider": provider, "model": model, "engines": await detect(),
            "agents_engine": agents_engine()}


def set_agents_engine(provider, model):
    """Built-in agents that use a local engine move to this one. Agents on
    cloud engines (e.g. the Supervisor on Claude Code) keep theirs."""
    from app.agents import store
    from app.services import connections
    local = {"splash"} | {"conn:" + c["id"] for c in connections.load() if c.get("local")}
    for a in store.list_agents():
        if (a.get("provider") or "splash") in local:
            store.save_agent({**a, "provider": provider, "model": model})


@router.post("/done")
async def done():
    save_state({"done_at": now()})
    return {"done": True}


@router.post("/reset")
async def reset():
    save_state({"done_at": None})
    return {"done": False}
