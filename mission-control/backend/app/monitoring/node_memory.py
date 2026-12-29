"""Which Ollama models a node has in memory, and loading or unloading them.

Asked from this Mac (GET /api/ps on the node), so the agent needs no update.
Loading a large model takes minutes, and Ollama gives up a load when the caller
goes away: it therefore runs here in the background, not in the web request.
Everything is kept in memory only.
"""
import asyncio
import time
from urllib.parse import urlparse

import httpx

TRANSPORT = None      # tests swap in a mock transport
STATE = {}            # node id -> {"at", "loaded": [...]}; missing = not Ollama or not reachable
JOBS = {}             # node id -> {"model", "since", "error", "task"}
RESTORED = {}         # node id -> models already brought back since its memory was last empty
LOAD_TIMEOUT = 1800
RETRY_SECONDS = 600
_refreshing = set()


def _client(timeout):
    return httpx.AsyncClient(timeout=httpx.Timeout(timeout, connect=3.0), trust_env=False,
                             follow_redirects=False, transport=TRANSPORT)


def _root(url):
    p = urlparse(url)
    return f"{p.scheme}://{p.netloc}"


async def refresh(nid, serve_url):
    if not serve_url:
        STATE.pop(nid, None)
        return
    if nid in _refreshing:
        return
    _refreshing.add(nid)
    try:
        async with _client(4.0) as c:
            r = await c.get(_root(serve_url) + "/api/ps")
        r.raise_for_status()
        STATE[nid] = {"at": time.time(), "loaded": [
            {"name": str(m["name"])[:200], "size_bytes": m.get("size"), "context": m.get("context_length"),
             "expires_at": m.get("expires_at")}
            for m in r.json()["models"] or [] if m.get("name")]}
    except (httpx.HTTPError, ValueError, KeyError, TypeError, AttributeError):
        STATE.pop(nid, None)   # LM Studio, vLLM, or not reachable
    finally:
        _refreshing.discard(nid)


def loaded(nid):
    """Names of the models in memory (last known, at most a few minutes old)."""
    s = STATE.get(nid)
    return [m["name"] for m in s["loaded"]] if s and time.time() - s["at"] < 180 else []


def public(nid):
    s, job = STATE.get(nid), JOBS.get(nid)
    if not s:
        return None
    return {"loaded": s["loaded"],
            "loading": {"model": job["model"], "since": job["since"]} if job and not job["error"] else None,
            "error": job["error"] if job else None}


async def _generate(serve_url, model, keep_alive, timeout):
    # An empty prompt only loads (or with keep_alive 0 unloads) the model.
    body = {"model": model, "stream": False}
    if keep_alive is not None:   # None = as long as the Ollama settings on the node say
        body["keep_alive"] = keep_alive
    async with _client(timeout) as c:
        r = await c.post(_root(serve_url) + "/api/generate", json=body)
    if r.status_code != 200:
        try:
            why = str(r.json().get("error") or "")[:200]
        except (ValueError, AttributeError):
            why = ""
        raise RuntimeError(why or f"HTTP {r.status_code}")


def start_load(nid, serve_url, model, keep_alive=-1):
    job = JOBS.get(nid)
    if job and not job["error"]:
        raise RuntimeError(f"The node is already loading {job['model']}")
    job = JOBS[nid] = {"model": model, "since": time.time(), "error": None}

    async def run():
        try:
            await _generate(serve_url, model, keep_alive, LOAD_TIMEOUT)
            JOBS.pop(nid, None)
        except (httpx.HTTPError, RuntimeError) as exc:
            job["error"] = f"Could not load {model}: {exc or type(exc).__name__}"
        await refresh(nid, serve_url)
    job["task"] = asyncio.create_task(run())


async def heartbeat(nid, serve_url):
    await refresh(nid, serve_url)
    restore(nid, serve_url)


def restore(nid, serve_url):
    """Load the models marked "keep" again after Ollama or the node restarted: the main
    model first, one at a time. Each is tried once until the memory is empty again, so
    two models that do not fit together never push each other out in turns."""
    from app.monitoring import nodes
    node = nodes.load()["nodes"].get(nid)
    keep = (node or {}).get("keep") or []
    if not keep or not node.get("enabled", True) or nid not in STATE:
        return
    job = JOBS.get(nid)
    if job and (not job["error"] or time.time() - job["since"] < RETRY_SECONDS):
        return
    present = loaded(nid)
    if not present:
        RESTORED.pop(nid, None)
    done = RESTORED.setdefault(nid, set())
    done.update(present)
    have = node["info"].get("models", [])
    for model in sorted(keep, key=lambda m: m != node.get("main_model")):
        if model in have and model not in done:
            done.add(model)
            start_load(nid, serve_url, model)
            return


def loading():
    """True while any node loads a model (the app does not restart itself then)."""
    return any(not j["error"] for j in JOBS.values())


async def ensure(serve_url, model):
    """Before a chat: load the model in a task of its own and wait for it. When the
    chat is stopped or its page closed, the load goes on, so the next question does
    not start from zero. Does nothing for other engines or when it is in memory."""
    from app.monitoring import nodes
    nid = next((n["id"] for n in nodes.load()["nodes"].values()
                if n.get("info", {}).get("serve_url") == serve_url), None)
    if nid is None:
        return
    job = JOBS.get(nid)
    if not (job and not job["error"]):
        await refresh(nid, serve_url)
        if nid not in STATE or model in loaded(nid):
            return
        start_load(nid, serve_url, model, keep_alive=None)
        job = JOBS[nid]
    if job["model"] == model:
        # wait() leaves the task running when this chat is cancelled
        await asyncio.wait([job["task"]])


async def unload(nid, serve_url, model):
    await _generate(serve_url, model, 0, 30)
    JOBS.pop(nid, None)
    await refresh(nid, serve_url)
