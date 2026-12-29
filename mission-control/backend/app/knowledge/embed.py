"""166D: local embeddings.

The embedding model is any OpenAI compatible /embeddings endpoint of a local
engine: the built-in one (services/embedder.py), Ollama, oMLX, LM Studio,
llama.cpp or another local connection (see embed_engines.py). Splash has no embeddings
endpoint today; it is asked anyway, so a later version that has one works.
Settings live in data/knowledge-settings.json. Without a model, or while the
engine is not running, search is lexical (BM25) only, which still works well
for code and config files.

Embeddings of private documents are only computed by LOCAL providers.
"""
import json
import os
import time

import httpx

from app.core.config import DATA_DIR

SETTINGS_FILE = DATA_DIR / "knowledge-settings.json"
BATCH = 32
MAX_CHARS = 8000
MIN_CHARS = 500
RETRY_AFTER = 20     # seconds an unreachable engine is left alone
TOO_LONG = ("too large", "too long", "context length", "context size", "maximum context", "exceeds")
SPLASH_NO_EMBEDDINGS = ("Splash has no embeddings endpoint, it only runs chat models. "
                        "Choose the built-in model or another engine for the embeddings.")

# why the last request failed (None after a good one); shown on the Knowledge page
LAST = {"error": None, "unreachable_at": 0.0}


class EmbeddingError(Exception):
    pass


def settings():
    try:
        s = json.loads(SETTINGS_FILE.read_text())
    except (OSError, ValueError):
        s = {}
    return {"provider": s.get("provider") or "none", "model": s.get("model") or "",
            "chunk_chars": int(s.get("chunk_chars") or 1500),
            "top_k": int(s.get("top_k") or 6)}


def save_settings(data):
    SETTINGS_FILE.parent.mkdir(parents=True, exist_ok=True)
    tmp = SETTINGS_FILE.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, indent=1))
    os.chmod(tmp, 0o600)
    os.replace(tmp, SETTINGS_FILE)
    reset()


def reset():
    """Forget the last failure, so the next request asks the engine again."""
    LAST.update(error=None, unreachable_at=0.0)


def enabled():
    s = settings()
    return s["provider"] != "none" and bool(s["model"])


def model_name():
    s = settings()
    return f"{s['provider']}:{s['model']}" if enabled() else None


async def _client(provider):
    if provider == "builtin":
        from app.services import embedder
        try:
            await embedder.ensure_running()
        except embedder.EmbedderError as exc:
            raise EmbeddingError(str(exc)) from exc
        return embedder.client(), "/v1/embeddings"
    if provider == "splash":
        from app.providers.splash import splash
        try:
            return splash.client(), "/v1/embeddings"
        except (OSError, RuntimeError) as exc:
            raise EmbeddingError(SPLASH_NO_EMBEDDINGS) from exc
    from app.services.connections import get_provider
    p = get_provider(provider)
    if p is None:
        raise EmbeddingError("The engine of the embedding model is not connected any more")
    if not p.local:
        raise EmbeddingError("Embeddings must use a local provider (documents stay on this Mac)")
    if not p.available():
        raise EmbeddingError(f"{p.name} is turned off or its API key is missing (Connections)")
    return p.client(), "/embeddings"


def error_text(r):
    """The engine's own words about a failed request."""
    try:
        data = r.json()
    except ValueError:
        return ""
    err = data.get("error") or data.get("detail") or data.get("message") if isinstance(data, dict) else None
    if isinstance(err, dict):
        err = err.get("message")
    return str(err)[:200] if err else ""


async def _request(c, path, model, texts, limit=MAX_CHARS):
    r = await c.post(path, json={"model": model, "input": [t[:limit] for t in texts]}, timeout=300)
    if r.status_code >= 400:
        why = error_text(r)
        if any(t in why.lower() for t in TOO_LONG) and (len(texts) > 1 or limit // 2 >= MIN_CHARS):
            # a small context (llama.cpp takes 512 tokens by default): one text
            # at a time, then shorter and shorter
            if len(texts) > 1:
                return [(await _request(c, path, model, [t], limit))[0] for t in texts]
            return await _request(c, path, model, texts, min(limit, len(texts[0])) // 2)
        raise EmbeddingError(f"Embedding request failed: HTTP {r.status_code}" + (f" ({why})" if why else ""))
    try:
        data = sorted(r.json().get("data") or [], key=lambda d: d.get("index", 0))
        vectors = [d["embedding"] for d in data]
    except (ValueError, AttributeError, KeyError, TypeError) as exc:
        raise EmbeddingError("The engine did not answer with embeddings") from exc
    if len(vectors) != len(texts) or not all(isinstance(v, list) and v for v in vectors):
        raise EmbeddingError("Embedding response has the wrong length")
    return vectors


async def embed(texts):
    """List of texts -> list of vectors (or None when embeddings are off).
    Every failure is an EmbeddingError; callers go on with keyword search."""
    if not enabled() or not texts:
        return None
    if time.monotonic() - LAST["unreachable_at"] < RETRY_AFTER and LAST["unreachable_at"]:
        raise EmbeddingError(LAST["error"] or "The embedding engine is not running")
    s = settings()
    out = []
    try:
        client, path = await _client(s["provider"])
        async with client as c:
            for i in range(0, len(texts), BATCH):
                out += await _request(c, path, s["model"], texts[i:i + BATCH])
    except httpx.HTTPError as exc:
        msg = "The embedding engine did not answer in time" if isinstance(exc, httpx.TimeoutException) \
            else "The embedding engine is not running or cannot be reached"
        LAST.update(error=msg, unreachable_at=time.monotonic())
        raise EmbeddingError(msg) from exc
    except EmbeddingError as exc:
        if s["provider"] == "splash" and "HTTP 40" in str(exc):
            exc = EmbeddingError(SPLASH_NO_EMBEDDINGS)
        LAST.update(error=str(exc), unreachable_at=0.0)
        raise exc
    reset()
    return out
