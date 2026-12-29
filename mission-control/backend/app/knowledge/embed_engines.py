"""Which local engines can make embeddings, and with which models.

Ollama, oMLX, LM Studio and llama.cpp all speak the OpenAI /v1/embeddings
API; they differ in how they tell an embedding model from a chat model:
Ollama by "capabilities", LM Studio by "type", oMLX by "model_type".
llama.cpp runs one model and must be started with --embeddings, so it is
asked for one tiny embedding. Splash has no such endpoint. The built-in model
(services/embedder.py) needs none of them.
"""
import asyncio
import re

import httpx
from fastapi import HTTPException

from app.knowledge import embed, ingest

TRANSPORT = None     # tests swap in a mock transport
NAMES = {"splash": "Splash", "ollama": "Ollama", "omlx": "oMLX", "lmstudio": "LM Studio",
         "llamacpp": "llama.cpp"}
ORDER = ["builtin", "splash", "ollama", "omlx", "lmstudio", "llamacpp"]
LOOKS_LIKE = re.compile(r"embed|bge-|(^|[/_-])(e5|gte|minilm|labse)([-_/]|$)|arctic-embed", re.I)
RERANK = re.compile(r"rerank", re.I)

# bge-m3: multilingual (Polish too), long texts, MIT licence.
DOWNLOADS = {
    "ollama": {"model": "bge-m3", "name": "bge-m3", "size_gb": 1.2},
    "omlx": {"model": "mlx-community/bge-m3-mlx-fp16", "name": "bge-m3", "size_gb": 1.2},
    "lmstudio": {"model": "https://huggingface.co/gpustack/bge-m3-GGUF@Q8_0", "name": "bge-m3", "size_gb": 0.6},
}
LLAMACPP_COMMAND = ("llama-server -hf gpustack/bge-m3-GGUF:Q8_0 --embeddings "
                    "-c 8192 -b 8192 -ub 8192 --port 8081")


def looks_like_embedding(name):
    return bool(LOOKS_LIKE.search(name or "")) and not RERANK.search(name or "")


def client():
    return httpx.AsyncClient(timeout=httpx.Timeout(5.0, connect=1.5), trust_env=False,
                             follow_redirects=False, transport=TRANSPORT)


async def _kind(c, api, headers, data):
    """The engine behind an "OpenAI compatible" connection."""
    owners = {str(m.get("owned_by") or "").lower() for m in data}
    if "omlx" in owners:
        return "omlx"
    if "llamacpp" in owners:
        return "llamacpp"
    from app.system import setup
    key = headers.get("Authorization", "").removeprefix("Bearer ") or None
    found = await setup.identify(c, api.rstrip("/").removesuffix("/v1"), None, key)
    return (found or {}).get("kind") or "openai_compatible"


async def _ollama_models(c, base, headers):
    r = await c.get(base + "/api/tags", headers=headers)
    r.raise_for_status()
    names = [m.get("name") for m in r.json().get("models") or [] if m.get("name")][:100]

    async def is_embedding(name):
        try:
            s = await c.post(base + "/api/show", json={"model": name}, headers=headers)
            caps = s.json().get("capabilities") if s.status_code == 200 else None
        except (httpx.HTTPError, ValueError, AttributeError):
            caps = None
        return "embedding" in caps if isinstance(caps, list) and caps else looks_like_embedding(name)
    flags = await asyncio.gather(*[is_embedding(n) for n in names])
    return [n for n, ok in zip(names, flags) if ok]


async def _lmstudio_models(c, base, headers, data):
    r = await c.get(base + "/api/v0/models", headers=headers)
    if r.status_code == 200:
        return [m["id"] for m in r.json().get("data") or [] if m.get("type") == "embeddings" and m.get("id")]
    return [m["id"] for m in data if looks_like_embedding(m["id"])]


async def describe(c, api, kind, headers):
    """{kind, status, models, note} of one engine at api (http://host:port/v1)."""
    api = api.rstrip("/")
    base = api.removesuffix("/v1")
    out = {"kind": kind, "status": "offline", "models": [], "note": None}
    try:
        r = await c.get(api + "/models", headers=headers)
        if r.status_code in (401, 403):
            return {**out, "status": "needs_key", "note": "It asks for an API key. Add the key under Connections."}
        r.raise_for_status()
        data = [m for m in r.json().get("data") or [] if isinstance(m, dict) and m.get("id")]
        if kind == "openai_compatible":
            kind = out["kind"] = await _kind(c, api, headers, data)
        if kind == "ollama":
            out["models"] = await _ollama_models(c, base, headers)
        elif kind == "lmstudio":
            out["models"] = await _lmstudio_models(c, base, headers, data)
        elif kind == "omlx" and any(m.get("model_type") for m in data):
            out["models"] = [m["id"] for m in data if m.get("model_type") == "embedding"]
        elif kind == "llamacpp" and len(data) == 1:
            t = await c.post(api + "/embeddings", json={"model": data[0]["id"], "input": "test"},
                             headers=headers, timeout=20)
            if t.status_code == 200:
                out["models"] = [data[0]["id"]]
            else:
                out["note"] = "This llama.cpp server runs a chat model. Start a second one with an embedding model:"
        else:
            out["models"] = [m["id"] for m in data if looks_like_embedding(m["id"])]
    except (httpx.HTTPError, ValueError, AttributeError, KeyError, TypeError):
        return {**out, "note": "It is not answering. Start it, then check again."}
    out["status"] = "ready" if out["models"] else "no_model"
    # the multilingual one first: it is the suggested choice
    out["models"].sort(key=lambda m: ("bge-m3" not in m.lower(), m.lower()))
    return out


async def splash_status():
    """Splash answers 404 here today. Asking keeps this right for later versions."""
    from app.providers.splash import splash
    out = {"id": "splash", "kind": "splash", "name": "Splash", "status": "unsupported", "models": [],
           "note": "Splash runs chat models only and has no embeddings endpoint. Keep it for chat "
                   "and use the built-in model for search; both run side by side."}
    try:
        async with splash.client() as c:
            r = await c.post("/v1/embeddings", json={}, timeout=3.0)
            if r.status_code in (200, 400, 422):
                models = (await c.get("/v1/models", timeout=5.0)).json().get("data") or []
                out.update(status="ready", note=None, models=[m["id"] for m in models if m.get("id")])
    except Exception:  # noqa: BLE001 - not set up or not running: same answer
        pass
    return out


def builtin_status():
    from app.services import embedder
    out = {"id": embedder.ID, "kind": "builtin", "name": "Built-in", "status": "no_model", "models": [],
           "command": None, "download": None, "job": embedder.public_job(),
           "note": "Runs bge-m3 inside this app, next to any chat engine. No other engine needed. It starts by "
                   "itself, uses about 1.5 GB of memory while it works and stops after 10 minutes without work."}
    if not embedder.supported():
        out.update(status="unsupported", note="The built-in model needs a Mac with Apple silicon. "
                                              "Ollama or LM Studio can do this job here.")
    elif embedder.installed():
        out.update(status="ready", models=[embedder.MODEL])
    else:
        out["download"] = {"model": embedder.REPO, "name": embedder.MODEL, "size_gb": 1.2}
    return out


def _headers(p):
    return p.headers() if p.available() else {}


async def listing():
    """Every engine for the picker: connected ones, running ones that are not
    connected yet, and the usual Mac engines that are missing."""
    from app.services import connections, engine_install
    from app.system import setup
    provs = [p for p in connections.all_providers() if p.local and p.conn.get("enabled", True)]
    async with client() as c:
        async def connected(p):
            d = await describe(c, p.base_url, p.conn["type"], _headers(p))
            return {"id": p.id, "name": p.name, **d}
        splash_row, found, *rows = await asyncio.gather(
            splash_status(), setup.detect(), *[connected(p) for p in provs])
        for e in found:
            if e["connected"] or e["kind"] == "splash" or any(setup._same(p.base_url, e["base_url"]) for p in provs):
                continue
            d = {"kind": e["kind"], "status": "needs_key", "models": [],
                 "note": "It asks for an API key. Add it under Connections."} if e["status"] == "needs_key" \
                else await describe(c, e["api"], e["kind"], {})
            rows.append({"id": None, "name": e["name"], "detected": e["id"], **d})
    have = {r["kind"] for r in rows}
    for kind in ORDER[2:]:
        if kind in have:
            continue
        here = engine_install.installed(kind) if kind in engine_install.ENGINES else False
        note = "Installed, but not running. Start it, then check again." if here \
            else "Not found on this Mac. You can install it under Connections."
        if kind == "llamacpp":
            note = "Not running. Install it with brew install llama.cpp, then start it with an embedding model:"
        elif kind == "omlx" and splash_row["status"] == "unsupported":
            note += " Splash and oMLX both start on port 8000: give oMLX another port, e.g. 8001."
        rows.append({"id": None, "name": NAMES[kind], "kind": kind, "status": "missing",
                     "models": [], "note": note})
    for r in rows:
        r["command"] = LLAMACPP_COMMAND if r["kind"] == "llamacpp" and r["status"] in ("missing", "no_model") else None
        r["download"] = DOWNLOADS.get(r["kind"]) if r["id"] and r["status"] in ("ready", "no_model") \
            and not any("bge-m3" in m.lower() for m in r["models"]) else None
        job = engine_install.JOBS.get(r["kind"])
        r["job"] = engine_install.public_job(job) if job and job["kind"] == "embedding" \
            and job.get("provider") == r["id"] else None
    rows.sort(key=lambda r: (r["status"] == "missing", ORDER.index(r["kind"]) if r["kind"] in ORDER else 9, r["name"]))
    return [await asyncio.to_thread(builtin_status), {**splash_row, "command": None, "download": None, "job": None}, *rows]


async def apply(data):
    """Save the settings, try the model once and bring the collections up to date."""
    embed.save_settings(data)
    if not embed.enabled():
        return {"test": None, "reindexing": 0}
    try:
        vec = (await embed.embed(["test"]))[0]
    except Exception as exc:  # noqa: BLE001
        return {"test": {"ok": False, "error": str(exc)[:300]}, "reindexing": 0}
    return {"test": {"ok": True, "dims": len(vec)}, "reindexing": ingest.start_reembed_all()}


def download(provider_id):
    """Download bge-m3 in this engine, then use it for the knowledge base."""
    from app.services import connections, engine_install
    p = connections.get_provider(provider_id)
    if p is None or not p.local:
        raise HTTPException(404, "Unknown local engine")

    async def work(job):
        async with client() as c:
            kind = (await describe(c, p.base_url, p.conn["type"], _headers(p)))["kind"]
        if kind != job["engine"]:
            raise engine_install.InstallError("This engine cannot download models from here")
        item = DOWNLOADS[kind]
        if kind == "ollama":
            await engine_install.pull_ollama(job, p.id, item["model"])
        elif kind == "lmstudio":
            await engine_install.pull_lmstudio(job, item["model"], item["name"])
        else:
            await engine_install.pull_omlx(job, item["model"], p.base_url.rstrip("/").removesuffix("/v1"))
        job.update(step="Trying the model", progress=None, detail=None)
        found = []
        for _ in range(10):      # engines need a moment to list a new model
            async with client() as c:
                found = (await describe(c, p.base_url, p.conn["type"], _headers(p)))["models"]
            if any("bge-m3" in m.lower() for m in found):
                break
            await asyncio.sleep(1)
        model = next((m for m in found if "bge-m3" in m.lower()), None)
        if model is None:
            raise engine_install.InstallError("Downloaded, but the engine does not list the model yet. Check again in a moment.")
        result = await apply({**embed.settings(), "provider": p.id, "model": model})
        if not result["test"]["ok"]:
            raise engine_install.InstallError(result["test"]["error"])
    return p, work


async def start_download(provider_id):
    from app.services import embedder, engine_install
    if provider_id == embedder.ID:
        if not embedder.supported():
            raise HTTPException(409, "The built-in model needs a Mac with Apple silicon")
        embedder.start_install(use=True)
        return embedder.public_job()
    p, work = download(provider_id)
    async with client() as c:
        kind = (await describe(c, p.base_url, p.conn["type"], _headers(p)))["kind"]
    if kind not in DOWNLOADS:
        raise HTTPException(409, "Models for this engine are downloaded outside the app")
    if kind != "ollama" and not re.match(r"https?://(127\.0\.0\.1|localhost)([:/]|$)", p.base_url):
        raise HTTPException(409, f"{p.name} runs on another computer. Download the model there.")
    job = engine_install.start(kind, "embedding", work, DOWNLOADS[kind]["name"])
    job["provider"] = p.id
    return engine_install.public_job(job)
