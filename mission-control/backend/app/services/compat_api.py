"""API for other apps: OpenAI, Anthropic and Ollama compatible endpoints.

Point any tool that speaks one of these APIs (Cursor, Raycast, Open WebUI,
Zed, scripts, n8n...) at Mac Local AI OS and it gets the same engines,
routing, secret masking and usage tracking as Ask AI:

  OpenAI     GET /v1/models, POST /v1/chat/completions   base URL http://<mac>:8090/v1
  Anthropic  POST /v1/messages                           base URL http://<mac>:8090
  Ollama     GET /api/tags, /api/version, POST /api/chat, /api/generate, /api/show

"Model" is an engine: auto (routing picks), splash (local) or conn:<id>.
Unknown names fall back to the default engine chosen here. Claude Code, Codex,
Antigravity, Grok Build and other command-line tools signed in with your own
subscription are not offered here: a personal plan is not an API for other apps.

Off by default (Settings › API for other apps). Every call needs an API key
made there ("Authorization: Bearer laios_..." or "x-api-key"); keys are
stored only as SHA-256 hashes. Apps on this Mac may be allowed without a key,
but never from a web page (requests with an Origin header always need a key).
Remote (tunnel) visits are refused.
"""
import hashlib
import json
import os
import secrets
import time
import uuid
from datetime import datetime, timezone

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import JSONResponse, StreamingResponse
from pydantic import BaseModel, ConfigDict, Field

from app.core.config import DATA_DIR
from app.services import audit_log

FILE = DATA_DIR / "compat-api.json"
DEFAULTS = {"enabled": False, "local_without_key": False, "default_engine": "auto", "memory": False,
            "masking": "default"}
ENGINE_RE = r"^(auto|splash|conn:[a-z0-9][a-z0-9_-]{0,39})$"
OLLAMA_PATHS = {"/api/tags", "/api/version", "/api/chat", "/api/generate", "/api/show"}
STATS = {"calls": 0, "last_at": None, "last_app": None}


def now():
    return datetime.now(timezone.utc).isoformat()


def load():
    try:
        raw = json.loads(FILE.read_text())
        raw = raw if isinstance(raw, dict) else {}
    except (OSError, ValueError):
        raw = {}
    s = {**DEFAULTS, **{k: raw[k] for k in DEFAULTS if k in raw}}
    from app.services.ai_gateway import subscription_cli
    if subscription_cli(s["default_engine"]):   # saved by a version that still offered them
        s["default_engine"] = "auto"
    s["keys"] = [k for k in raw.get("keys") or [] if isinstance(k, dict) and k.get("hash")]
    return s


def save(s):
    FILE.parent.mkdir(parents=True, exist_ok=True)
    tmp = FILE.with_suffix(".tmp")
    tmp.write_text(json.dumps(s, indent=1))
    os.chmod(tmp, 0o600)
    os.replace(tmp, FILE)


def _hash(key):
    return hashlib.sha256(key.encode()).hexdigest()


# ---- who is calling ---------------------------------------------------------------------

class CompatError(Exception):
    def __init__(self, status, message, kind="invalid_request_error"):
        super().__init__(message)
        self.status, self.message, self.kind = status, message, kind


def _error(status, message, kind="invalid_request_error"):
    return CompatError(status, message, kind)


async def error_handler(request, exc):
    """OpenAI / Anthropic / Ollama style error bodies."""
    path = request.url.path
    if path.startswith("/api/"):
        return JSONResponse({"error": exc.message}, status_code=exc.status)
    if path == "/v1/messages":
        return JSONResponse({"type": "error", "error": {"type": exc.kind, "message": exc.message}}, status_code=exc.status)
    return JSONResponse({"error": {"message": exc.message, "type": exc.kind, "code": None}}, status_code=exc.status)


async def primed(gen):
    """Start the answer before the response begins, so engine errors become a proper HTTP error."""
    try:
        first = await gen.__anext__()
    except StopAsyncIteration:
        first = ""
        gen = None

    async def rest():
        if first:
            yield first
        if gen is not None:
            async for p in gen:
                yield p
    return rest()


def caller(request: Request):
    """-> name of the key (or 'this Mac'); raises when not allowed."""
    s = load()
    if not s["enabled"]:
        raise _error(403, "The API for other apps is off. Turn it on in Mac Local AI OS: Settings › API for other apps.")
    from app.services import remote_access
    if request.headers.get(remote_access.MARKER):
        raise _error(403, "The API for other apps is not available through remote access")
    auth = request.headers.get("authorization", "")
    key = auth[7:].strip() if auth.lower().startswith("bearer ") else request.headers.get("x-api-key", "").strip()
    if key:
        h = _hash(key)
        for k in s["keys"]:
            if secrets.compare_digest(k["hash"], h):
                k["last_used"] = now()
                k["uses"] = int(k.get("uses") or 0) + 1
                save(s)
                return k["name"]
        raise _error(401, "Invalid API key", "authentication_error")
    client = (request.client.host if request.client else "")
    if s["local_without_key"] and client in ("127.0.0.1", "::1") and not request.headers.get("origin"):
        return "this Mac"
    raise _error(401, "Missing API key (Authorization: Bearer laios_...)", "authentication_error")


async def engine_ids():
    from app.services.ai_gateway import subscription_cli
    from app.services.router_api import engines
    return [e for e in await engines() if e.get("available") and not subscription_cli(e["id"])]


def gw_subscription(pid):
    from app.services.ai_gateway import subscription_cli
    return subscription_cli(pid)


def pick_engine(model, s, known):
    m = (model or "").strip().lower()
    for prefix in ("laios/", "laios-", "local-ai-os/"):
        if m.startswith(prefix):
            m = m[len(prefix):]
    if m in ("auto", "default", ""):
        return "auto" if m == "auto" else s["default_engine"]
    if m in known:
        return m
    if gw_subscription(m):
        raise _error(403, "Claude Code, Codex, Antigravity, Grok Build and other subscription command-line tools answer only "
                          "inside Mac Local AI OS. Use auto, a local model or a connection with an API key.",
                     "permission_error")
    if m.startswith("local") and "splash" in known:
        return "splash"
    return s["default_engine"]


# ---- running a chat through the gateway ---------------------------------------------------

def _text_of(content, pictures):
    """OpenAI / Anthropic content (string or parts) -> text; pictures become app picture markers."""
    if isinstance(content, str):
        return content
    out = []
    for part in content or []:
        if not isinstance(part, dict):
            continue
        t = part.get("type")
        if t == "text":
            out.append(str(part.get("text") or ""))
        elif t in ("image_url", "image"):
            data = None
            if t == "image_url":
                url = str((part.get("image_url") or {}).get("url") or "")
                if url.startswith("data:") and ";base64," in url:
                    data = url.split(";base64,", 1)[1]
            else:
                src = part.get("source") or {}
                if src.get("type") == "base64":
                    data = src.get("data")
            if data:
                pictures.append(data)
    return "\n".join(x for x in out if x)


def _store_pictures(pictures):
    import base64

    from app.services import images
    markers = []
    for i, b64 in enumerate(pictures[:4]):
        try:
            pic = images.store(f"api-picture-{i + 1}.png", base64.b64decode(b64, validate=False))
            markers.append(pic["marker"])
        except Exception:  # noqa: BLE001 - a broken picture is skipped
            continue
    return markers


async def run_chat(engine, messages, system, temperature, max_tokens, s):
    """Async generator of answer text pieces, through ai_gateway.chat (same path as Ask AI)."""
    from app.services import ai_gateway as gw
    msgs = [{"role": m["role"], "content": m["content"]} for m in messages if m["content"].strip()]
    while msgs and msgs[0]["role"] == "assistant":
        msgs.pop(0)
    if not msgs or msgs[-1]["role"] != "user":
        raise _error(400, "The last message must come from the user")
    body = gw.ChatRequest(provider=engine, stream=True, masking=s["masking"], memory=bool(s["memory"]),
                          messages=msgs, system_prompt=system or None, identity=False, for_app=True,
                          temperature=max(0.0, min(float(temperature if temperature is not None else 0.6), 2.0)),
                          max_tokens=max(1, min(int(max_tokens or 4096), 32768)))
    try:
        resp = await gw.chat(body)
    except HTTPException as exc:
        detail = exc.detail if isinstance(exc.detail, str) else json.dumps(exc.detail)[:500]
        raise _error(exc.status_code, detail, "api_error")
    if isinstance(resp, dict):
        yield ((resp.get("choices") or [{}])[0].get("message") or {}).get("content") or ""
        return
    buf, error, got = "", None, False
    async for chunk in resp.body_iterator:
        buf += chunk.decode() if isinstance(chunk, bytes) else chunk
        buf = buf.replace("\r\n", "\n")
        while "\n\n" in buf:
            block, buf = buf.split("\n\n", 1)
            lines = block.split("\n")
            ev = next((ln[6:].strip() for ln in lines if ln.startswith("event:")), None)
            payload = "\n".join(ln[5:].lstrip() for ln in lines if ln.startswith("data:"))
            if not payload or payload == "[DONE]":
                continue
            try:
                obj = json.loads(payload)
            except ValueError:
                continue
            if ev == "gateway_error":
                error = obj.get("error") or "The engine stopped with an error"
                continue
            if ev:
                continue
            for ch in obj.get("choices") or []:
                d = (ch.get("delta") or {}).get("content")
                if d:
                    got = True
                    yield d
    if not got and error:
        raise _error(502, str(error)[:500], "api_error")


async def prepare(request, model, raw_messages, system=None):
    who = caller(request)
    s = load()
    known = {e["id"] for e in await engine_ids()}
    engine = pick_engine(model, s, known)
    pictures, messages, sys_parts = [], [], [system] if system else []
    for m in raw_messages or []:
        if not isinstance(m, dict):
            continue
        role = m.get("role")
        text = _text_of(m.get("content"), pictures)
        if role == "system":
            sys_parts.append(text)
        elif role in ("user", "assistant") and text.strip():
            messages.append({"role": role, "content": text})
    if pictures and messages and messages[-1]["role"] == "user":
        markers = _store_pictures(pictures)
        if markers:
            messages[-1]["content"] += "\n\n" + "\n".join(markers)
    STATS.update(calls=STATS["calls"] + 1, last_at=now(), last_app=who)
    return engine, messages, "\n\n".join(x for x in sys_parts if x), s


def _tokens(text):
    return max(1, len(text) // 4)


# ---- the router ---------------------------------------------------------------------------

api = APIRouter(tags=["compat"])


@api.get("/v1/models")
async def openai_models(request: Request):
    caller(request)
    items = [{"id": "auto", "object": "model", "created": 0, "owned_by": "mac-local-ai-os"}]
    items += [{"id": e["id"], "object": "model", "created": 0, "owned_by": "mac-local-ai-os", "name": e["name"]}
              for e in await engine_ids()]
    return {"object": "list", "data": items}


@api.post("/v1/chat/completions")
async def openai_chat(request: Request):
    body = await _json(request)
    engine, messages, system, s = await prepare(request, body.get("model"), body.get("messages"))
    model = body.get("model") or engine
    cid = "chatcmpl-" + uuid.uuid4().hex[:24]
    created = int(time.time())
    gen = await primed(run_chat(engine, messages, system, body.get("temperature"),
                                body.get("max_completion_tokens") or body.get("max_tokens"), s))
    prompt_tokens = _tokens(system + "".join(m["content"] for m in messages))
    if body.get("stream"):
        async def events():
            first = True
            out = ""
            try:
                async for piece in gen:
                    out += piece
                    delta = {"role": "assistant", "content": piece} if first else {"content": piece}
                    first = False
                    yield "data: " + json.dumps({"id": cid, "object": "chat.completion.chunk", "created": created,
                                                 "model": model, "choices": [{"index": 0, "delta": delta,
                                                                              "finish_reason": None}]}) + "\n\n"
            except CompatError as exc:
                yield "data: " + json.dumps({"error": {"message": exc.message, "type": exc.kind}}) + "\n\n"
            final = {"id": cid, "object": "chat.completion.chunk", "created": created, "model": model,
                     "choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}]}
            if (body.get("stream_options") or {}).get("include_usage"):
                final["usage"] = {"prompt_tokens": prompt_tokens, "completion_tokens": _tokens(out),
                                  "total_tokens": prompt_tokens + _tokens(out)}
            yield "data: " + json.dumps(final) + "\n\n"
            yield "data: [DONE]\n\n"
        return StreamingResponse(events(), media_type="text/event-stream")
    text = "".join([p async for p in gen])
    return {"id": cid, "object": "chat.completion", "created": created, "model": model,
            "choices": [{"index": 0, "message": {"role": "assistant", "content": text}, "finish_reason": "stop"}],
            "usage": {"prompt_tokens": prompt_tokens, "completion_tokens": _tokens(text),
                      "total_tokens": prompt_tokens + _tokens(text)}}


@api.post("/v1/messages")
async def anthropic_messages(request: Request):
    body = await _json(request)
    system = body.get("system")
    if isinstance(system, list):
        system = "\n".join(str(b.get("text") or "") for b in system if isinstance(b, dict))
    engine, messages, system, s = await prepare(request, body.get("model"), body.get("messages"), system)
    model = body.get("model") or engine
    mid = "msg_" + uuid.uuid4().hex[:24]
    gen = await primed(run_chat(engine, messages, system, body.get("temperature"), body.get("max_tokens"), s))
    in_tokens = _tokens((system or "") + "".join(m["content"] for m in messages))
    if body.get("stream"):
        def ev(name, data):
            return f"event: {name}\ndata: {json.dumps({'type': name, **data})}\n\n"

        async def events():
            yield ev("message_start", {"message": {"id": mid, "type": "message", "role": "assistant", "model": model,
                                                   "content": [], "stop_reason": None,
                                                   "usage": {"input_tokens": in_tokens, "output_tokens": 0}}})
            yield ev("content_block_start", {"index": 0, "content_block": {"type": "text", "text": ""}})
            out = ""
            try:
                async for piece in gen:
                    out += piece
                    yield ev("content_block_delta", {"index": 0, "delta": {"type": "text_delta", "text": piece}})
            except CompatError as exc:
                yield ev("error", {"error": {"type": "api_error", "message": exc.message}})
                return
            yield ev("content_block_stop", {"index": 0})
            yield ev("message_delta", {"delta": {"stop_reason": "end_turn", "stop_sequence": None},
                                       "usage": {"output_tokens": _tokens(out)}})
            yield ev("message_stop", {})
        return StreamingResponse(events(), media_type="text/event-stream")
    text = "".join([p async for p in gen])
    return {"id": mid, "type": "message", "role": "assistant", "model": model,
            "content": [{"type": "text", "text": text}], "stop_reason": "end_turn", "stop_sequence": None,
            "usage": {"input_tokens": in_tokens, "output_tokens": _tokens(text)}}


# ---- Ollama ---------------------------------------------------------------------------------

def _ollama_model(e):
    return {"name": e, "model": e, "modified_at": now(), "size": 0, "digest": hashlib.sha256(e.encode()).hexdigest(),
            "details": {"format": "api", "family": "mac-local-ai-os", "parameter_size": "", "quantization_level": ""}}


@api.get("/api/version")
async def ollama_version(request: Request):
    caller(request)
    return {"version": "0.9.0"}


@api.get("/api/tags")
async def ollama_tags(request: Request):
    caller(request)
    return {"models": [_ollama_model("auto")] + [_ollama_model(e["id"]) for e in await engine_ids()]}


@api.post("/api/show")
async def ollama_show(request: Request):
    caller(request)
    body = await _json(request)
    name = str(body.get("model") or body.get("name") or "auto")
    return {"modelfile": "", "parameters": "", "template": "", "details": _ollama_model(name)["details"],
            "model_info": {}, "capabilities": ["completion", "vision"]}


async def _ollama(request, body, messages, system):
    engine, msgs, system, s = await prepare(request, body.get("model"), messages, system)
    model = body.get("model") or engine
    opts = body.get("options") or {}
    gen = await primed(run_chat(engine, msgs, system, opts.get("temperature"), opts.get("num_predict"), s))
    return model, gen


@api.post("/api/chat")
async def ollama_chat(request: Request):
    body = await _json(request)
    messages = []
    for m in body.get("messages") or []:
        if isinstance(m, dict):
            parts = [{"type": "text", "text": str(m.get("content") or "")}]
            parts += [{"type": "image", "source": {"type": "base64", "data": b}} for b in m.get("images") or []]
            messages.append({"role": m.get("role"), "content": parts})
    model, gen = await _ollama(request, body, messages, None)
    return await _ollama_reply(body, model, gen, chat=True)


@api.post("/api/generate")
async def ollama_generate(request: Request):
    body = await _json(request)
    parts = [{"type": "text", "text": str(body.get("prompt") or "")}]
    parts += [{"type": "image", "source": {"type": "base64", "data": b}} for b in body.get("images") or []]
    model, gen = await _ollama(request, body, [{"role": "user", "content": parts}], body.get("system"))
    return await _ollama_reply(body, model, gen, chat=False)


async def _ollama_reply(body, model, gen, chat):
    def piece(text, done):
        out = {"model": model, "created_at": now(), "done": done}
        if chat:
            out["message"] = {"role": "assistant", "content": text}
        else:
            out["response"] = text
        if done:
            out["done_reason"] = "stop"
        return out
    if body.get("stream", True):
        async def lines():
            try:
                async for p in gen:
                    yield json.dumps(piece(p, False)) + "\n"
            except CompatError as exc:
                yield json.dumps({"error": exc.message}) + "\n"
                return
            yield json.dumps(piece("", True)) + "\n"
        return StreamingResponse(lines(), media_type="application/x-ndjson")
    return piece("".join([p async for p in gen]), True)


async def _json(request):
    try:
        body = await request.json()
    except ValueError:
        raise _error(400, "The body must be JSON")
    if not isinstance(body, dict):
        raise _error(400, "The body must be a JSON object")
    return body


# ---- settings API (for the app) -------------------------------------------------------------

def _authorize(request: Request):
    from app.services.model_operations import authorize
    return authorize(request)


router = APIRouter(prefix="/api/v1/compat-api", tags=["compat"], dependencies=[Depends(_authorize)])


def _admin(request: Request):
    if (getattr(request.state, "principal", None) or {}).get("role", "admin") != "admin":
        raise HTTPException(403, "Only an admin can change the API for other apps")


def view():
    s = load()
    return {**{k: s[k] for k in DEFAULTS}, "stats": STATS,
            "keys": [{k: x.get(k) for k in ("id", "name", "prefix", "created_at", "last_used", "uses")} for x in s["keys"]]}


@router.get("")
async def get_view(request: Request):
    _admin(request)
    return view()


class SettingsBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    enabled: bool | None = None
    local_without_key: bool | None = None
    memory: bool | None = None
    default_engine: str | None = Field(default=None, max_length=60, pattern=ENGINE_RE)
    masking: str | None = Field(default=None, pattern=r"^(default|full|off)$")


@router.put("/settings")
async def put_settings(body: SettingsBody, request: Request):
    _admin(request)
    if gw_subscription(body.default_engine):
        raise HTTPException(422, "Subscription command-line tools cannot answer the API for other apps")
    s = load()
    fields = {k: v for k, v in body.model_dump().items() if v is not None}
    s.update(fields)
    save(s)
    audit_log.record("compat_api.settings", fields)
    return view()


class KeyBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str = Field(min_length=1, max_length=60)


@router.post("/keys")
async def new_key(body: KeyBody, request: Request):
    _admin(request)
    s = load()
    if len(s["keys"]) >= 50:
        raise HTTPException(409, "Too many keys")
    key = "laios_" + secrets.token_urlsafe(32)
    s["keys"].append({"id": uuid.uuid4().hex[:10], "name": body.name.strip(), "prefix": key[:10] + "…",
                      "hash": _hash(key), "created_at": now(), "last_used": None, "uses": 0})
    save(s)
    audit_log.record("compat_api.key_created", {"name": body.name.strip()})
    return {**view(), "new_key": key}


@router.delete("/keys/{kid}")
async def delete_key(kid: str, request: Request):
    _admin(request)
    s = load()
    s["keys"] = [k for k in s["keys"] if k.get("id") != kid]
    save(s)
    audit_log.record("compat_api.key_deleted", {"id": kid})
    return view()
