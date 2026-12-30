import asyncio
import json
from contextlib import aclosing, asynccontextmanager
import logging
import time
from datetime import datetime
from typing import Literal
from uuid import UUID

import anyio
import httpx

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field, ConfigDict

from app.providers.splash import splash
from app.providers.cli import CLI_PROVIDERS, MODEL_RE, CliError
from app.services import model_operations as management
from app.services import conversation_messages as history_store
from app.services import router as routing
from app.services import connections as connection_store
from app.services import policies
from app.services import audit_log
from app.services import masking
from app.services import chat_backups
from app.services.source_rules import PAGE_RULES

log = logging.getLogger("local_ai.gateway")

KEEPALIVE_SECONDS = 15


async def with_keepalive(source, every=None):
    """SSE stream with a comment line (": keepalive") whenever nothing was sent for
    `every` seconds, so proxies on the way (DashX, nginx, Cloudflare) do not drop the
    connection while an engine thinks and the browser can tell a dead connection.
    The source generator runs in one pump task for its whole life (its context
    managers stay in one task); a keepalive goes only between two SSE events."""
    every = every or KEEPALIVE_SECONDS
    q = asyncio.Queue(maxsize=8)
    end = object()

    async def pump():
        try:
            async for item in source:
                await q.put(item)
        except asyncio.CancelledError:
            raise
        except BaseException as exc:  # noqa: BLE001 - handed to the reader
            await q.put(exc)
            return
        await q.put(end)

    task = asyncio.create_task(pump())
    boundary = True
    try:
        while True:
            try:
                item = await asyncio.wait_for(q.get(), every)
            except asyncio.TimeoutError:
                if boundary:
                    yield ": keepalive\n\n"
                continue
            if item is end:
                return
            if isinstance(item, BaseException):
                raise item
            text = item.decode() if isinstance(item, bytes) else item
            boundary = text == "\n" or text.endswith("\n\n")
            yield item
    finally:
        if not task.done():
            task.cancel()
            try:
                await task
            except BaseException:  # noqa: BLE001
                pass

CHECKPOINT_INTERVAL = 2.0
START_WITHIN = 30.0     # seconds for the server to start sending a handed-off answer
_watchers = set()


def _watch_start(started, turn, release):
    """If the browser hangs up before the answer even starts, the answer's own
    clean-up never runs: free the engine and close the turn here instead."""
    async def watch():
        await asyncio.sleep(START_WITHIN)
        if started["yes"]:
            return
        started["yes"] = True
        log.warning("answer never started (client gone?): releasing the engine")
        try:
            if turn is not None:
                await finalize_safely(turn["conversation_id"], turn["assistant_message_id"], "", "interrupted", {})
        finally:
            release()
    try:
        task = asyncio.get_running_loop().create_task(watch())
    except RuntimeError:
        return
    _watchers.add(task)
    task.add_done_callback(_watchers.discard)

router = APIRouter(
    prefix="/api/v1/ai",
    tags=["ai-gateway"],
)

open_answers = 0   # answers being streamed now, from any engine
chat_active = False
lock_owner = None          # "chat" | "background" while the local engine is held
last_chat_at = 0.0         # time.monotonic() of the last chat on the local engine
BACKGROUND_WAIT = 25.0     # a chat waits this long for background work to finish


class Message(BaseModel):
    model_config = ConfigDict(extra="forbid")

    role: Literal["system", "user", "assistant"]
    content: str = Field(
        min_length=1,
        max_length=2_000_000,
    )


NATIVE_WEB_RULES = (
    "Use your web search and web fetch tools to check current facts before answering. "
    "Prefer primary sources (official vendor advisories, NVD, CISA, government or company sites) over blogs. "
    "Read each page once; stop searching as soon as official sources agree. "
    "Start the answer with a short title as a Markdown H1 line (# Title), in the language of the answer. "
    "Give the answer with the source link next to each key fact, and say plainly when something "
    "could not be verified. Do not ask follow-up questions; answer with what you found. " + PAGE_RULES)


class ChatRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    # auto | splash | claude_code | codex | conn:<connection id> (164B)
    provider: str = Field(
        default="splash",
        pattern=r"^(auto|splash|claude_code|codex|antigravity|grok|conn:[a-z0-9][a-z0-9_-]{0,39})$",
    )
    # 162H: explicit OK to send text with detected secrets to a cloud CLI.
    allow_sensitive: bool = False
    # Secret masking for cloud providers: default settings, off for this
    # request, or full (also IPs and host names).
    masking: Literal["default", "off", "full"] = "default"
    model: str | None = Field(
        default=None,
        max_length=512,
    )
    messages: list[Message] = Field(
        min_length=1,
        max_length=512,
    )
    temperature: float = Field(
        default=0.6,
        ge=0,
        le=2,
    )
    max_tokens: int = Field(
        default=8192,
        ge=1,
        le=32768,
    )
    # Grows with each repeat of a word, so a local model leaves a loop. Only sent to
    # Splash. Not for long JSON or code: there the repeats are wanted.
    frequency_penalty: float | None = Field(default=None, ge=-2, le=2)
    stream: bool = True
    # When set, the gateway stores the turn in SQLite and builds the
    # context from the saved history. Only the last user message of
    # `messages` is used as the new prompt (plus an optional leading
    # system message).
    conversation_id: UUID | None = None
    # 162E: optional system prompt (sent before the history) and
    # reasoning effort. "auto" leaves the model default untouched;
    # none/low/medium/high is sent as reasoning_effort ("on"/"off" are
    # accepted aliases for high/none).
    system_prompt: str | None = Field(default=None, max_length=100_000)
    # Introduce itself with the assistant's name (Settings > Assistant). The API
    # for other apps turns it off: those apps bring their own prompts.
    identity: bool = True
    # Asked by the API for other apps: the subscription CLIs are left out, also as
    # Auto choice and as backup.
    for_app: bool = False
    # Talk mode: shorter web research (fewer pages) so the answer starts fast.
    voice: bool = False
    reasoning: Literal["auto", "none", "low", "medium", "high", "on", "off"] = "auto"
    preset: str | None = Field(default=None, max_length=60)
    # 166G: knowledge collections used for retrieval (RAG) on this turn.
    knowledge: list[str] = Field(default_factory=list, max_length=20)
    # 172D: live web search before the answer. None = automatic (Auto
    # routing turns it on for live info / research questions).
    web: bool | None = None
    # Memory about the user (Memory page): relevant facts go into the system
    # message, "remember ..." is saved, a local model learns after the answer.
    memory: bool = True


class StreamAccumulator:
    """Collects assistant text and stats from OpenAI style SSE lines."""

    def __init__(self):
        self.content = ""
        self.reasoning = ""
        self.finish = None
        self.usage = {}
        self.timings = {}
        self.started = time.monotonic()
        self.first_token = None
        self.first_answer = None
        self.cost = None

    def feed(self, line):
        if not line.startswith("data:"):
            return

        data = line[5:].strip()

        if not data or data == "[DONE]":
            return

        try:
            chunk = json.loads(data)
        except ValueError:
            return

        if not isinstance(chunk, dict):
            return

        for choice in chunk.get("choices") or []:
            delta = choice.get("delta") or {}
            thought = delta.get("reasoning_content") or delta.get("reasoning")

            if isinstance(thought, str) and thought:
                if self.first_token is None:
                    self.first_token = time.monotonic()
                self.reasoning += thought

            text = delta.get("content")

            if isinstance(text, str) and text:
                if self.first_token is None:
                    self.first_token = time.monotonic()
                self.content += text
                # Thinking inside <think>...</think> is not the answer yet.
                if self.first_answer is None and (
                    "</think>" in self.content
                    or not self.content.lstrip().startswith("<think>")
                ):
                    self.first_answer = time.monotonic()

            if choice.get("finish_reason"):
                self.finish = choice["finish_reason"]

        if isinstance(chunk.get("usage"), dict):
            self.usage = chunk["usage"]

        if isinstance(chunk.get("timings"), dict):
            self.timings = chunk["timings"]

        if isinstance(chunk.get("cost_usd"), (int, float)):
            self.cost = float(chunk["cost_usd"])

    def stats(self):
        elapsed = time.monotonic() - self.started
        stats = {"duration": round(elapsed, 3)}

        if self.first_token is not None:
            stats["ttft"] = round(self.first_token - self.started, 3)

        if self.first_answer is not None:
            stats["time_to_answer"] = round(self.first_answer - self.started, 3)

        thinking = len(self.reasoning)
        if self.content.lstrip().startswith("<think>"):
            thinking += len(self.content.split("</think>", 1)[0])
        if thinking:
            stats["reasoning_chars"] = thinking

        tokens = self.usage.get("completion_tokens")
        prompt_tokens = self.usage.get("prompt_tokens")

        if tokens is None:
            tokens = self.timings.get("predicted_n")
        if prompt_tokens is None:
            prompt_tokens = self.timings.get("prompt_n")

        if tokens is not None:
            stats["tokens"] = tokens
        if prompt_tokens is not None:
            stats["prompt_tokens"] = prompt_tokens

        speed = self.timings.get("predicted_per_second")
        if speed is None and tokens and self.first_token is not None:
            decode = time.monotonic() - self.first_token
            if decode > 0:
                speed = tokens / decode
        if speed is not None:
            stats["speed"] = round(float(speed), 2)

        if self.finish:
            stats["finish"] = self.finish

        if self.cost is not None:
            stats["cost_usd"] = round(self.cost, 6)

        return stats


async def finalize_safely(
    conversation_id, message_id, content, status, stats, reasoning=""
):
    """Store the final assistant message even if the request was cancelled."""
    with anyio.CancelScope(shield=True):
        try:
            await history_store.finalize_response(
                conversation_id,
                message_id,
                content,
                status,
                stats,
                reasoning=reasoning,
            )
        except Exception:
            log.exception("Failed to finalize assistant message %s", message_id)


def with_sources(stats, sources, route=None, masked=None, web=None):
    """Message stats + the sources and (Auto) the routing decision, so a
    saved answer shows where it came from after a reload."""
    out = {**stats, "sources": sources} if sources else dict(stats)
    if route:
        out["route"] = route
    elif web:
        out["web"] = web
    if masked:
        out["masked"] = masked
    return out


class LineUnmasker:
    """Puts the real values back into streamed OpenAI style SSE lines."""

    FIELDS = ("content", "reasoning_content", "reasoning")

    def __init__(self, masker):
        self.masker = masker
        self.parts = {}

    def line(self, line):
        if not line.startswith("data:"):
            return line
        data = line[5:].strip()
        if not data or data == "[DONE]":
            return line
        try:
            chunk = json.loads(data)
        except ValueError:
            return self.masker.unmask(line)
        if not isinstance(chunk, dict):
            return line
        for i, choice in enumerate(chunk.get("choices") or []):
            delta = choice.get("delta") if isinstance(choice, dict) else None
            if not isinstance(delta, dict):
                continue
            for f in self.FIELDS:
                if isinstance(delta.get(f), str):
                    key = (i, f)
                    if key not in self.parts:
                        self.parts[key] = masking.StreamUnmasker(self.masker)
                    delta[f] = self.parts[key].feed(delta[f])
            msg = choice.get("message")
            if isinstance(msg, dict) and isinstance(msg.get("content"), str):
                msg["content"] = self.masker.unmask(msg["content"])
        return "data: " + json.dumps(chunk)

    def flush(self):
        """A last chunk with any held-back text, or None."""
        delta = {}
        for (i, f), um in self.parts.items():
            rest = um.flush()
            if rest and i == 0:
                delta[f] = rest
        if not delta:
            return None
        return "data: " + json.dumps({"choices": [{"index": 0, "delta": delta}]})


def upstream_error(exc):
    if isinstance(exc, CliError):
        return HTTPException(502, str(exc))

    if isinstance(exc, TimeoutError):
        return HTTPException(504, "Provider timed out")

    if isinstance(exc, httpx.TimeoutException):
        return HTTPException(504, "Provider request timed out")

    if isinstance(exc, httpx.HTTPStatusError):
        return HTTPException(
            502,
            f"Provider returned HTTP {exc.response.status_code}",
        )

    if exc.__class__.__name__ == "ProviderError":
        return HTTPException(502, str(exc))

    return HTTPException(503, "Provider unavailable")


def provider_label(pid):
    if pid in CLI_PROVIDERS:
        return CLI_PROVIDERS[pid].name
    if pid == "splash":
        return "The local model"
    p = connection_store.get_provider(pid) if pid.startswith("conn:") else None
    return p.name if p is not None else pid


def image_support(pid, model=None):
    """-> ("yes" | "maybe" | "no", reason) for pictures on this engine."""
    from app.services import images as pics
    conn = None
    if pid.startswith("conn:"):
        p = connection_store.get_provider(pid, model)
        conn = dict(getattr(p, "conn", None) or {}) if p is not None else None
    return pics.capability(pid, model, conn)


JUDGE_TOKENS = 400


async def research_judge(chat_source, chat_model, chat_local, background=False):
    """A local model that checks web results during research: the chat's own
    engine when it is local, else the local engine most agents use. Returns
    (judge or None, release). Questions and results never go to the cloud
    for this check."""
    def noop():
        return None

    # The small helper model takes this work when it is installed: the main model
    # keeps chatting. Background work starts it; a chat only uses it if it is up.
    from app.services import helper_model
    helper = await helper_model.judge(wait=background)
    if helper is not None:
        return helper

    src, mdl, release = None, None, noop
    if chat_local and getattr(chat_source, "completion", None) is not None:
        src, mdl = chat_source, chat_model
    else:
        try:
            from app.agents import llm
            pid = llm.local_default()
            cand, local = llm.resolve(pid)
        except Exception:  # noqa: BLE001
            return None, noop
        if not local or getattr(cand, "completion", None) is None:
            return None, noop
        if hasattr(cand, "available") and not cand.available():
            return None, noop
        if cand is splash:
            try:
                await reserve_chat(background=background)
            except HTTPException:
                return None, noop
            release = release_chat
        try:
            ids = [m["id"] for m in await cand.models()]
        except Exception:  # noqa: BLE001
            ids = []
        mdl = (getattr(cand, "conn", {}) or {}).get("default_model") or (ids[0] if ids else None)
        if not mdl:
            release()
            return None, noop
        src = cand

    async def judge(msgs):
        p = {"model": mdl, "messages": msgs, "temperature": 0,
             "max_tokens": JUDGE_TOKENS, "stream": False}
        if src is splash:
            p["reasoning_effort"] = "none"
        res = await src.completion(p)
        msg = ((res.get("choices") or [{}])[0].get("message") or {})
        return msg.get("content") or ""

    return judge, release


async def reserve_chat(background=False):
    """Takes the local engine (Splash runs one request at a time). Background work
    (memory learning) never waits and never makes a chat fail: a chat that finds
    the engine held by background work waits for it (a few seconds) instead."""
    global chat_active, lock_owner, last_chat_at

    if management.shutting_down:
        raise HTTPException(503, "Backend is shutting down")

    lock = management.operation_lock
    if not background:
        last_chat_at = time.monotonic()
    if lock.locked():
        if background or lock_owner != "background":
            raise HTTPException(
                409,
                "Model manager or inference is busy",
            )
        try:
            await asyncio.wait_for(lock.acquire(), BACKGROUND_WAIT)
        except asyncio.TimeoutError:
            raise HTTPException(409, "Model manager or inference is busy") from None
    else:
        await lock.acquire()

    try:
        if management.shutting_down:
            raise HTTPException(503, "Backend is shutting down")

        info = await asyncio.to_thread(management.inventory)

        if info["operation_locked"]:
            raise HTTPException(409, "CLI manager is busy")

        runtime = await management.runtime_status()

        if not runtime.get("ready"):
            raise HTTPException(503, "Splash is not ready")

        if runtime.get("active_requests") != 0:
            raise HTTPException(409, "Splash is busy")

        chat_active = True
        lock_owner = "background" if background else "chat"

    except BaseException:
        lock.release()
        raise


def release_chat():
    global chat_active, lock_owner

    chat_active = False
    lock_owner = None
    management.operation_lock.release()


def quiet_for():
    """Seconds since the last chat asked for the local engine (inf if none yet)."""
    return float("inf") if not last_chat_at else time.monotonic() - last_chat_at


cli_locks = {pid: asyncio.Lock() for pid in CLI_PROVIDERS}


@router.get(
    "/providers",
    dependencies=[Depends(management.authorize)],
)
async def providers():
    from app.agents import llm as agent_llm
    try:
        models = await splash.models()
        available = True
    except Exception:
        models = []
        available = False

    result = [{
        "id": splash.id,
        "name": splash.name,
        "local": True,
        "available": available,
        "models": models,
    }]

    for provider in CLI_PROVIDERS.values():
        result.append({
            "id": provider.id,
            "name": provider.name,
            "local": False,
            "kind": "cli",
            "chat_only": provider.chat_only,
            "available": provider.available(),
            "models": await provider.models(),
        })

    for provider in connection_store.all_providers():
        models = []
        if provider.available():
            try:
                models = await provider.models()
            except Exception:
                models = []
        result.append({
            "id": provider.id,
            "name": provider.name,
            "local": provider.local,
            "kind": "connection",
            "type": provider.conn["type"],
            "chat_only": agent_llm.chat_only(provider.id),
            "available": provider.available() and bool(models),
            "default_model": provider.conn.get("default_model"),
            "models": models,
        })

    rules = policies.load()
    for item in result:
        ok, reason = policies.allowed(item["id"], item["local"], rules)
        item["allowed"] = ok
        if not ok:
            item["blocked_reason"] = reason

    return {"providers": result, "local_only": rules.local_only}


def subscription_cli(provider_id):
    """A command-line AI tool signed in with somebody's own plan: the four built in
    ones and any added by hand. Their terms do not let the plan serve other apps."""
    if provider_id in CLI_PROVIDERS:
        return True
    if not str(provider_id or "").startswith("conn:"):
        return False
    return (connection_store.find(provider_id[5:]) or {}).get("type") == "cli"


async def availability(for_app=False):
    """Which engines can take a chat right now (reachable, installed and
    allowed by the security policy), plus display names. for_app: only those
    that may answer the API for other apps."""
    rules = policies.load()
    try:
        await splash.models()
        splash_up = True
    except Exception:
        splash_up = False
    available = {"splash": splash_up}
    names = {"splash": "Local model (Splash)"}
    for pid, p in CLI_PROVIDERS.items():
        available[pid] = p.available()
        names[pid] = p.name
    local_fallbacks, cloud_ids = [], []
    for conn in connection_store.all_providers():
        names[conn.id] = conn.name
        if conn.local:
            local_fallbacks.append(conn.id)
        else:
            cloud_ids.append(conn.id)
        available[conn.id] = bool(conn.available())
    for pid in list(available):
        local = pid == "splash" or pid in local_fallbacks
        if not policies.allowed(pid, local, rules)[0]:
            available[pid] = False
        if for_app and subscription_cli(pid):
            available[pid] = False
    return available, local_fallbacks, cloud_ids, names


async def new_ask(body):
    """The user's new message, for choosing the task type. "And in Chicago?"
    after a weather question keeps the question it belongs to."""
    from app.services import weather
    ask = body.messages[-1].content
    before = [m.content for m in body.messages[:-1] if m.role == "user"][-1:]
    if not before and body.conversation_id is not None:
        before = await history_store.last_user_text(body.conversation_id)
    if before and len(ask) < 160 and weather.is_weather(before[0]) and weather.places(ask):
        return before[0] + "\n" + ask
    return ask


async def route_info(text, deep=False, ask=None, for_app=False):
    available, local_fallbacks, cloud_ids, names = await availability(for_app)
    return routing.explain(text, available, local_fallbacks, names=names,
                           cloud_ids=cloud_ids, deep=deep, ask=ask)


@router.get("/quick-runs", dependencies=[Depends(management.authorize)])
async def quick_runs(limit: int = Query(default=30, ge=1, le=200)):
    """Quick research answers (one Claude Code / Codex run with its own web
    search), so they are listed with the agent jobs in Activity & Runs."""
    import sqlite3
    from app.services import conversation_store
    try:
        con = sqlite3.connect(f"file:{conversation_store.DB_PATH}?mode=ro", uri=True, timeout=2)
        try:
            rows = con.execute(
                "SELECT a.id, a.conversation_id, u.content, a.content, a.provider, a.model, a.stats_json, "
                "u.created_at, a.updated_at, a.status FROM messages a JOIN messages u ON "
                "u.conversation_id = a.conversation_id AND u.position = a.position - 1 "
                "WHERE a.role='assistant' AND u.role='user' AND a.stats_json LIKE '%\"native\": true%' "
                "ORDER BY a.created_at DESC LIMIT ?", (limit,)).fetchall()
        finally:
            con.close()
    except sqlite3.Error:
        return {"runs": []}
    out = []
    for mid, cid, question, answer, provider, model, stats_json, started, ended, status in rows:
        try:
            stats = json.loads(stats_json or "{}")
        except ValueError:
            stats = {}
        web = (stats.get("route") or {}).get("web") or stats.get("web") or {}
        if not web.get("native"):
            continue
        out.append({
            "id": mid, "conversation_id": cid, "question": question, "answer": answer,
            "status": "completed" if status == "complete" else status,
            "provider": provider, "engine": web.get("engine") or provider, "model": model,
            "created_at": started, "finished_at": ended, "seconds": stats.get("duration"),
            "tokens_in": stats.get("prompt_tokens") or 0, "tokens_out": stats.get("tokens") or 0,
            "cost_usd": stats.get("cost_usd") or 0, "reuse": web.get("reuse")})
    return {"runs": out}


class BackupModel(BaseModel):
    model_config = ConfigDict(extra="forbid")
    provider: str = Field(pattern=r"^(splash|[a-z][a-z0-9_]{1,40}|conn:[A-Za-z0-9_.:-]{1,80})$")
    model: str | None = Field(default=None, max_length=200)


class BackupSettings(BaseModel):
    model_config = ConfigDict(extra="forbid")
    enabled: bool | None = None
    backups: list[BackupModel] | None = Field(default=None, max_length=chat_backups.MAX_BACKUPS + 4)


@router.get("/backups", dependencies=[Depends(management.authorize)])
async def get_backups():
    """Backup models for Hub and Ask AI chats (2nd, 3rd... model)."""
    return chat_backups.load()


@router.put("/backups", dependencies=[Depends(management.authorize)])
async def put_backups(body: BackupSettings):
    data = body.model_dump(exclude_none=True)
    return chat_backups.save(data)


@router.get(
    "/gateway/status",
    dependencies=[Depends(management.authorize)],
)
async def gateway_status():
    return {
        "provider": "splash",
        "chat_active": chat_active,
        "busy": management.operation_lock.locked(),
        "local_only": True,
        "cli_busy": {
            pid: lock.locked() for pid, lock in cli_locks.items()
        },
    }


@router.post(
    "/chat",
    dependencies=[Depends(management.authorize)],
)
async def chat(body: ChatRequest):

    total_chars = sum(
        len(message.content)
        for message in body.messages
    )

    if total_chars > 4_000_000:
        raise HTTPException(413, "Conversation too large")

    if body.messages[-1].role != "user":
        raise HTTPException(400, "Last message must be user")

    route = None
    prompt_text = "\n".join(
        [m.content for m in body.messages] + [body.system_prompt or ""]
    )

    if body.conversation_id is not None and body.provider != "splash":
        # Cloud providers get the whole saved history, so scan it too.
        prompt_text += "\n" + await history_store.history_text(
            body.conversation_id
        )

    if body.for_app and subscription_cli(body.provider):
        raise HTTPException(403, f"{provider_label(body.provider)} runs on your own subscription and answers only inside "
                                 "Mac Local AI OS, not through the API for other apps.")

    if body.provider == "auto":
        info = await route_info(prompt_text, ask=await new_ask(body), for_app=body.for_app)
        if info["chosen"] is None:
            raise HTTPException(503, "No suitable provider available")
        routing.log_decision(info, "ask")
        route = routing.Route(info["chosen"], info["reason"])
        route.explain = info
        body.provider = route.provider
        body.model = None
        if info["sensitive"]:
            body.allow_sensitive = False

    # An engine that just ran out of its plan limit (or lost its sign-in) is
    # skipped for a while: the next backup model answers straight away.
    switch_info = None
    if body.stream:
        from app.agents import llm as agent_llm
        out = agent_llm.is_out(body.provider)
        if out:
            avail = (await availability(body.for_app))[0]
            nxt = chat_backups.chain(body.provider, body.model, route.explain if route else None, avail)
            if nxt:
                switch_info = {
                    "from": provider_label(body.provider) + (f" / {body.model}" if body.model else ""),
                    "to": provider_label(nxt[0]["provider"]) + (f" / {nxt[0]['model']}" if nxt[0]["model"] else ""),
                    "provider": nxt[0]["provider"], "model": nxt[0]["model"],
                    "problem": out["kind"], "skipped": True,
                    "until": round(out["until"]), "failed": [out["reason"][:300]]}
                body.provider, body.model = nxt[0]["provider"], nxt[0]["model"]
                if route is not None:
                    route.provider = body.provider

    from app.services import images as pics
    last_has_pics = pics.has_images([body.messages[-1].model_dump()])
    if route is not None and last_has_pics and image_support(body.provider)[0] == "no":
        better = next((c["id"] for c in route.explain.get("candidates") or []
                       if c.get("eligible") and image_support(c["id"])[0] == "yes"), None)
        if better is None:
            raise HTTPException(400, "None of the engines that are ready can see pictures. "
                                     "Set up Claude Code, Codex, a cloud API or a local vision model.")
        route.reason = f"{route.reason}; the picture needs an engine that can see it"
        route.explain = {**route.explain, "chosen": better}
        route.provider = better
        body.provider = better
    if last_has_pics:
        cap, why = image_support(body.provider, body.model)
        if cap == "no":
            raise HTTPException(400, pics.refuse_text(provider_label(body.provider), why))

    cli = CLI_PROVIDERS.get(body.provider)
    http = None
    if cli is None and body.provider != "splash":
        http = connection_store.get_provider(body.provider, body.model)
        if http is None:
            raise HTTPException(404, "Unknown provider")

    is_local = body.provider == "splash" or (http is not None and http.local)
    masker = None if is_local else masking.for_cloud(None, body.masking)
    smart_info = None
    if masker is not None:
        try:
            smart_info = await masking.prepare(masker, prompt_text)
        except masking.SmartCheckFailed as exc:
            raise HTTPException(503, f"The privacy check could not run on this Mac ({exc}), so nothing was sent "
                                     f"to {provider_label(body.provider)}. Start a local model, or turn off the smart "
                                     "check or fail-closed in Security > Secret masking.")

    def masked_view(text):
        # Secrets that masking hides never reach the cloud, so the
        # sensitive data check runs on the text as it will be sent.
        if not masker:
            return text
        view = masking.Masker(masker.s)
        view.people = list(masker.people)
        return view.mask(text)

    findings = [] if is_local else routing.sensitive_findings(masked_view(prompt_text))
    rules = policies.check_chat(
        body.provider, is_local, findings, body.allow_sensitive
    )

    from app.usage import budgets
    try:
        budgets.check(provider=body.provider, chat=True)
    except budgets.BudgetExceeded as exc:
        raise HTTPException(402, str(exc))

    if http is not None:
        if not http.available():
            raise HTTPException(
                503, f"{http.name} is disabled or its API key is missing"
            )
        release = (lambda: None)
        source = http
    elif cli is None:
        await reserve_chat()
        release = release_chat
        source = splash
    else:
        if not cli.available():
            raise HTTPException(503, f"{cli.name} is not installed" if cli.name.endswith("CLI") else f"{cli.name} CLI is not installed")
        lock = cli_locks[cli.id]
        if lock.locked():
            raise HTTPException(409, f"{cli.name} is busy")
        await lock.acquire()
        release = lock.release
        source = cli

    handed_off = False
    turn = None

    try:
        models = await source.models()
        available = {item["id"] for item in models}

        if not available:
            raise HTTPException(503, "No model available")

        model = body.model or (
            http.conn.get("default_model") if http is not None else None
        ) or models[0]["id"]

        if model not in available and not (body.provider in CLI_PROVIDERS and MODEL_RE.fullmatch(model)):
            raise HTTPException(400, "Model unavailable")

        if not is_local and rules.audit_cloud_chats:
            audit_log.record("cloud.chat", {
                "provider": body.provider,
                "model": model,
                "chars": len(prompt_text),
                "sensitive_override": bool(findings),
                "masking": "on" if masker else "off",
            })

        messages = [
            message.model_dump()
            for message in body.messages
        ]
        earlier_asks = [m.content for m in body.messages[:-1] if m.role == "user"][-2:]

        if body.conversation_id is not None:
            turn = await history_store.begin_turn(
                body.conversation_id,
                body.messages[-1].content,
                model,
                body.temperature,
                body.max_tokens,
                provider=body.provider,
                extra_settings={
                    "system_prompt": body.system_prompt or "",
                    "reasoning": body.reasoning,
                    "preset": body.preset,
                },
            )

            messages = turn["messages"]
            earlier_asks = [m["content"] for m in messages[:-1] if m["role"] == "user"][-2:]

            if body.messages[0].role == "system" and not body.system_prompt:
                messages = [body.messages[0].model_dump(), *messages]

        image_table = {}
        if pics.has_images(messages):
            if image_support(body.provider, model)[0] == "no":
                messages = [{**m, "content": pics.plain(m["content"])} if isinstance(m.get("content"), str) else m
                            for m in messages]
            else:
                messages, image_table = pics.detach(messages)

        def with_images(msgs):
            return pics.attach_openai(msgs, image_table) if image_table else msgs

        if body.system_prompt and body.system_prompt.strip():
            messages = [
                {"role": "system", "content": body.system_prompt},
                *[m for m in messages if m["role"] != "system"],
            ]

        if body.identity:
            from app.services import assistant
            who = assistant.identity(body.provider, model)
            if who:
                sys_i = next((i for i, m in enumerate(messages) if m["role"] == "system"), None)
                if sys_i is not None and isinstance(messages[sys_i].get("content"), str):
                    messages = [*messages[:sys_i], {**messages[sys_i], "content": who + "\n\n" + messages[sys_i]["content"]},
                                *messages[sys_i + 1:]]
                else:
                    messages = [{"role": "system", "content": who}, *messages]

        if body.memory:
            from app.services import user_memory
            last_text = pics.plain(body.messages[-1].content)
            notes = []
            saved = user_memory.apply_explicit(last_text, str(body.conversation_id) if body.conversation_id else None)
            if saved:
                notes.append(f"The app's memory just handled the user's request ({saved}). Confirm it in one short sentence in the user's language.")
            mem_text, _mem_info = user_memory.context(
                last_text, cloud=not is_local,
                exclude_conversation=str(body.conversation_id) if body.conversation_id else None)
            if mem_text:
                notes.insert(0, mem_text)
            if notes:
                block = "\n\n".join(notes)
                if messages and messages[0]["role"] == "system":
                    messages = [{"role": "system", "content": messages[0]["content"] + "\n\n" + block}, *messages[1:]]
                else:
                    messages = [{"role": "system", "content": block}, *messages]
            if not saved:
                user_memory.learn_later(last_text, str(body.conversation_id) if body.conversation_id else None)

        sources = []
        web_info = None
        if body.knowledge:
            from app.knowledge import search as knowledge_search
            hits = await knowledge_search.search(
                body.knowledge, body.messages[-1].content,
                knowledge_search.embed.settings()["top_k"])
            rag_text, sources = knowledge_search.rag_context(hits)
            if rag_text:
                if not is_local:
                    policies.check_chat(
                        body.provider, False,
                        routing.sensitive_findings(masked_view(rag_text)),
                        body.allow_sensitive,
                    )
                if messages and messages[0]["role"] == "system":
                    messages = [{"role": "system", "content":
                                 messages[0]["content"] + "\n\n" + rag_text},
                                *messages[1:]]
                else:
                    messages = [{"role": "system", "content": rag_text}, *messages]

        # Auto decided already; an engine picked by hand (Antigravity, Claude
        # Code, Splash...) gets the same live data for live/research questions.
        if body.web is not None:
            want_web = body.web
        elif route is not None:
            want_web = bool(route.explain.get("web"))
        else:
            want_web = routing.classify(body.messages[-1].content)[0] in routing.WEB_CATEGORIES
        do_web = bool(want_web and not routing.sensitive_findings(body.messages[-1].content))
        # Quick mode: Claude Code / Codex search and read the web themselves in one
        # read-only run (much faster than our search + page reading + a second model).
        # Talk mode keeps the short own research: it starts speaking sooner.
        native_web = bool(do_web and cli is not None and getattr(cli, "native_web", False)
                          and not body.voice and body.stream)
        if native_web:
            do_web = False
            web_info = {"native": True, "provider": body.provider, "engine": cli.name}
            hint = (f"Today is {datetime.now().astimezone():%A, %d %B %Y, %H:%M %Z}. " + NATIVE_WEB_RULES)
            if messages and messages[0]["role"] == "system":
                messages = [{"role": "system", "content": messages[0]["content"] + "\n\n" + hint}, *messages[1:]]
            else:
                messages = [{"role": "system", "content": hint}, *messages]
        # The same question was answered recently: start from that answer, check what is new.
        reuse_info = None
        if (native_web or do_web) and not body.voice:
            from app.services import reuse
            last_text = body.messages[-1].content
            try:
                prev = reuse.from_anywhere(last_text, str(body.conversation_id) if body.conversation_id else None,
                                           cloud=not is_local) if reuse.worth_reusing(last_text) else None
            except Exception:  # noqa: BLE001
                log.exception("Looking for an earlier answer failed")
                prev = None
            if prev:
                reuse_info = reuse.info(prev)
                if isinstance(web_info, dict) and web_info.get("native"):
                    web_info["reuse"] = reuse_info
                note = reuse.block(prev).strip()
                if messages and messages[0]["role"] == "system":
                    messages = [{"role": "system", "content": messages[0]["content"] + "\n\n" + note}, *messages[1:]]
                else:
                    messages = [{"role": "system", "content": note}, *messages]
        web_first = len(sources) + 1
        payload = None

        async def add_web(on_step=None, mask=False):
            """Research the web (search, check with a local model, refine)
            and put the results into the system message."""
            nonlocal messages, sources, web_info
            from app.services import live
            judge, done_judge = await research_judge(source, model, is_local)
            try:
                web_text, web_sources, web_info = await live.web_context(
                    body.messages[-1].content, first=web_first, judge=judge, on_step=on_step,
                    brief=body.voice,
                    earlier=earlier_asks)
            finally:
                done_judge()
            sources = sources + web_sources
            if web_text:
                if mask and masker is not None:
                    web_text = masker.mask(web_text)
                    if mask_info is not None:
                        mask_info.update(masker.summary())
                if messages and messages[0]["role"] == "system":
                    messages = [{"role": "system", "content":
                                 messages[0]["content"] + "\n\n" + web_text},
                                *messages[1:]]
                else:
                    messages = [{"role": "system", "content": web_text}, *messages]
                if payload is not None:
                    payload["messages"] = with_images(messages)

        if do_web and not body.stream:
            await add_web()

        route_summary = None
        if route is not None:
            route_summary = {
                "provider": route.provider, "reason": route.reason,
                "category": route.explain["category_label"], "web": web_info,
                "candidates": [{k: c[k] for k in ("id", "name", "fit", "eligible", "note")}
                               for c in route.explain["candidates"][:6]],
            }

        if masker is not None:
            messages = masker.mask_messages(messages)

        mask_info = None
        if not is_local:
            mask_info = {"active": masker is not None, "mode": body.masking, "smart": smart_info,
                         **(masker.summary() if masker else {"total": 0, "by_category": {}})}
            if masker is not None and rules.audit_cloud_chats:
                audit_log.record("cloud.masked", {
                    "provider": body.provider, "total": mask_info["total"],
                    "by_category": mask_info["by_category"]})

        payload = {
            "model": model,
            "messages": messages,
            "temperature": body.temperature,
            "max_tokens": body.max_tokens,
            "stream": body.stream,
        }
        if source is splash and body.frequency_penalty is not None:
            payload["frequency_penalty"] = body.frequency_penalty
        if image_table:
            payload["messages"] = with_images(payload["messages"])

        # Splash (and Open WebUI) use the OpenAI style reasoning_effort.
        effort = {"on": "high", "off": "none"}.get(body.reasoning, body.reasoning)
        if effort != "auto":
            payload["reasoning_effort"] = effort

        completion = (
            splash.completion if source is splash
            else getattr(source, "completion", None)
        )

        if not body.stream and completion is None:
            raise HTTPException(400, "This provider supports streaming only")

        if not body.stream:
            def unmask_result(result):
                if masker is None:
                    return result
                for choice in result.get("choices") or []:
                    msg = choice.get("message") or {}
                    for f in ("content", "reasoning_content", "reasoning"):
                        if isinstance(msg.get(f), str):
                            msg[f] = masker.unmask(msg[f])
                return result

            extra = {}
            if sources:
                extra["sources"] = sources
            if mask_info:
                extra["masked"] = mask_info
            if turn is None:
                result = unmask_result(await completion(payload))
                return {**result, **extra}

            started = time.monotonic()

            try:
                result = unmask_result(await completion(payload))
            except BaseException:
                await finalize_safely(
                    turn["conversation_id"],
                    turn["assistant_message_id"],
                    "",
                    "failed",
                    {},
                )
                raise

            choice = (result.get("choices") or [{}])[0]
            reply = choice.get("message") or {}
            content = reply.get("content") or ""
            reasoning = (
                reply.get("reasoning_content") or reply.get("reasoning") or ""
            )
            usage = result.get("usage") or {}
            stats = {"duration": round(time.monotonic() - started, 3)}
            if usage.get("completion_tokens") is not None:
                stats["tokens"] = usage["completion_tokens"]
            if usage.get("prompt_tokens") is not None:
                stats["prompt_tokens"] = usage["prompt_tokens"]
            if choice.get("finish_reason"):
                stats["finish"] = choice["finish_reason"]

            await finalize_safely(
                turn["conversation_id"],
                turn["assistant_message_id"],
                content,
                "complete",
                with_sources(stats, sources, route_summary, mask_info, web_info),
                reasoning,
            )

            return {
                **result,
                **extra,
                "conversation": {
                    key: turn[key]
                    for key in (
                        "conversation_id",
                        "user_message_id",
                        "assistant_message_id",
                        "title",
                    )
                },
            }

        @asynccontextmanager
        async def upstream_lines():
            if cli is not None:
                extra_args = {"web": True} if native_web else {}
                async with aclosing(cli.stream(
                        messages, model, images=pics.pictures(image_table) if image_table else None,
                        **extra_args)) as gen:
                    yield gen
                return

            if http is not None:
                if str(body.provider).startswith("conn:node-"):
                    from app.monitoring import node_memory
                    await node_memory.ensure(http.conn["base_url"], model)
                async with aclosing(http.stream(payload)) as gen:
                    yield gen
                return

            async with splash.client() as client:
                async with client.stream(
                    "POST",
                    "/v1/chat/completions",
                    json=payload,
                ) as response:
                    response.raise_for_status()
                    yield response.aiter_lines()

        def plain_for_local(msgs):
            if masker is None:
                return msgs
            return [{**m, "content": masker.unmask(m["content"])} if isinstance(m.get("content"), str) else m
                    for m in msgs]

        async def open_backup(opt):
            """Get a backup engine ready, with the same policies, budgets and
            masking as the main one. Returns (lines, release, local, model)."""
            from app.usage import budgets as bud
            pid, bmodel = opt["provider"], opt.get("model")
            bcli = CLI_PROVIDERS.get(pid)
            bhttp = None
            if pid == "splash":
                blocal = True
            elif bcli is not None:
                blocal = False
            else:
                bhttp = connection_store.get_provider(pid, bmodel)
                if bhttp is None:
                    raise RuntimeError("unknown engine")
                blocal = bool(bhttp.local)
            ok, why = policies.allowed(pid, blocal)
            if not ok:
                raise RuntimeError(f"blocked: {why}")
            if not blocal:
                if masker is None and masking.for_cloud(None, body.masking) is not None:
                    raise RuntimeError("the main engine was local, so the text was not masked")
                policies.check_chat(pid, False, findings, body.allow_sensitive)
            bud.check(provider=pid, chat=True)
            if image_table and image_support(pid, bmodel)[0] == "no":
                raise RuntimeError("cannot see pictures")
            if bcli is not None:
                if not bcli.available():
                    raise RuntimeError("not installed")
                block = cli_locks[pid]
                if block.locked():
                    raise RuntimeError("busy")
                await block.acquire()
                brelease = block.release
                bsource = bcli
            elif bhttp is not None:
                if not bhttp.available():
                    raise RuntimeError("disabled or its API key is missing")
                brelease = (lambda: None)
                bsource = bhttp
            else:
                await reserve_chat()
                brelease = release_chat
                bsource = splash
            try:
                bmodels = await bsource.models()
                ids = [m["id"] for m in bmodels]
                bmodel = bmodel or ((bhttp.conn.get("default_model") if bhttp is not None else None)
                                    or (ids[0] if ids else None))
                if not bmodel or (ids and bmodel not in ids
                                  and not (bcli is not None and MODEL_RE.fullmatch(bmodel))):
                    raise RuntimeError("no model available")
            except BaseException:
                brelease()
                raise
            msgs = plain_for_local(messages) if blocal else messages

            @asynccontextmanager
            async def lines():
                if bcli is not None:
                    extra_args = {"web": True} if native_web and getattr(bcli, "native_web", False) else {}
                    async with aclosing(bcli.stream(
                            msgs, bmodel, images=pics.pictures(image_table) if image_table else None,
                            **extra_args)) as gen:
                        yield gen
                    return
                bpayload = {**payload, "model": bmodel, "messages": with_images(msgs)}
                bpayload.pop("frequency_penalty", None)
                if bsource is splash and body.frequency_penalty is not None:
                    bpayload["frequency_penalty"] = body.frequency_penalty
                if bhttp is not None:
                    async with aclosing(bhttp.stream(bpayload)) as gen:
                        yield gen
                    return
                async with splash.client() as client:
                    async with client.stream("POST", "/v1/chat/completions", json=bpayload) as response:
                        response.raise_for_status()
                        yield response.aiter_lines()
            return lines, brelease, blocal, bmodel

        def saved_stats(stats):
            out = with_sources(stats, sources, route_summary, mask_info, web_info)
            if switch_info:
                out["switched"] = switch_info
            return out

        async def research_events():
            """Runs the web research while streaming its steps, with
            keep-alive comments so proxies (DashX: 30 s idle) keep the line open."""
            queue = asyncio.Queue()

            async def on_step(item):
                await queue.put(item)

            task = asyncio.create_task(add_web(on_step, mask=True))
            try:
                while not task.done() or not queue.empty():
                    try:
                        item = await asyncio.wait_for(queue.get(), timeout=5)
                    except asyncio.TimeoutError:
                        if not task.done():
                            yield ": keep-alive\n\n"
                        continue
                    yield "event: research\ndata: " + json.dumps(item) + "\n\n"
                try:
                    await task
                except Exception:
                    log.exception("Web research failed")
            finally:
                if not task.done():
                    task.cancel()
            if route_summary is not None:
                route_summary["web"] = web_info
            yield "event: web\ndata: " + json.dumps(web_info) + "\n\n"

        started = {"yes": False}

        async def generate():
            nonlocal release, switch_info
            global open_answers
            if started["yes"]:      # too late: the watchdog already closed this turn
                yield "event: gateway_error\ndata: " + json.dumps({"error": "The answer was cancelled"}) + "\n\n"
                return
            started["yes"] = True
            open_answers += 1
            done = False
            status = "failed"
            acc = StreamAccumulator()
            last_checkpoint = time.monotonic()

            try:
                if route is not None:
                    yield (
                        "event: route\n"
                        "data: "
                        + json.dumps({**route_summary, "model": model})
                        + "\n\n"
                    )

                if turn is not None:
                    yield (
                        "event: conversation\n"
                        "data: "
                        + json.dumps({
                            key: turn[key]
                            for key in (
                                "conversation_id",
                                "user_message_id",
                                "assistant_message_id",
                                "title",
                            )
                        })
                        + "\n\n"
                    )

                if reuse_info:
                    yield "event: reuse\ndata: " + json.dumps(reuse_info) + "\n\n"
                if do_web:
                    async for chunk in research_events():
                        yield chunk
                elif native_web:
                    yield "event: web\ndata: " + json.dumps(web_info) + "\n\n"

                if sources:
                    yield (
                        "event: sources\n"
                        "data: " + json.dumps({"sources": sources}) + "\n\n"
                    )

                if mask_info:
                    yield (
                        "event: masked\n"
                        "data: " + json.dumps(mask_info) + "\n\n"
                    )

                unmasker = LineUnmasker(masker) if masker is not None else None
                if switch_info:
                    yield "event: switched\ndata: " + json.dumps(switch_info) + "\n\n"

                answering = None   # None = the engine picked for this chat, else a backup
                backups_left = None
                tried = []
                probe = StreamAccumulator()
                while True:
                    try:
                        async with (upstream_lines() if answering is None else answering[0]()) as lines:
                            async for line in lines:
                                if line.strip() == "data: [DONE]":
                                    done = True
                                    rest = unmasker.flush() if unmasker else None
                                    if rest:
                                        if turn is not None:
                                            acc.feed(rest)
                                        yield rest + "\n\n"
                                elif unmasker is not None:
                                    line = unmasker.line(line)
                                probe.feed(line)

                                if turn is not None:
                                    acc.feed(line)

                                    if (
                                        time.monotonic() - last_checkpoint
                                        >= CHECKPOINT_INTERVAL
                                    ):
                                        last_checkpoint = time.monotonic()
                                        try:
                                            await history_store.checkpoint_response(
                                                turn["conversation_id"],
                                                turn["assistant_message_id"],
                                                acc.content,
                                                saved_stats(acc.stats()),
                                                reasoning=acc.reasoning,
                                            )
                                        except Exception:
                                            log.exception("Checkpoint failed")

                                yield line + "\n"
                        break
                    except (asyncio.CancelledError, GeneratorExit):
                        raise
                    except Exception as exc:
                        # Plan limit used up / subscription problem before any answer
                        # text: the next backup model answers instead.
                        reason = str(getattr(exc, "detail", None) or exc) or exc.__class__.__name__
                        cur = body.provider if answering is None else answering[4]["provider"]
                        cur_label = provider_label(cur) + f" / {model if answering is None else answering[3]}"
                        kind = None if (done or probe.content) else chat_backups.problem(cur, reason)
                        if not kind:
                            raise
                        from app.agents import llm as agent_llm
                        agent_llm.mark_out(cur, kind, reason)
                        audit_log.record("chat.fallback", {"from": cur_label, "kind": kind, "reason": reason[:300]})
                        tried.append(f"{cur_label}: {reason}"[:400])
                        if backups_left is None:
                            backups_left = chat_backups.chain(
                                body.provider, body.model, route.explain if route else None,
                                (await availability(body.for_app))[0])
                        opened = None
                        while backups_left and opened is None:
                            cand = backups_left.pop(0)
                            if cand["provider"] == cur or agent_llm.is_out(cand["provider"]):
                                continue
                            try:
                                opened = (*(await open_backup(cand)), cand)
                            except Exception as exc2:  # noqa: BLE001
                                tried.append(f"{provider_label(cand['provider'])}: "
                                             f"{getattr(exc2, 'detail', None) or exc2}"[:400])
                        if opened is None:
                            raise
                        release()
                        release = opened[1]
                        answering = opened
                        unmasker = LineUnmasker(masker) if (masker is not None and not opened[2]) else None
                        probe = StreamAccumulator()
                        switch_info = {
                            "from": (switch_info or {}).get("from") or cur_label,
                            "to": provider_label(opened[4]["provider"]) + f" / {opened[3]}",
                            "provider": opened[4]["provider"], "model": opened[3],
                            "problem": kind, "skipped": False, "failed": tried[:]}
                        yield "event: switched\ndata: " + json.dumps(switch_info) + "\n\n"

                if done:
                    status = "complete"

                if not done:
                    yield (
                        "event: gateway_error\n"
                        'data: {"error":"Incomplete stream"}\n\n'
                    )

            except (asyncio.CancelledError, GeneratorExit):
                status = "cancelled"
                raise

            except Exception as exc:
                error = upstream_error(exc)

                yield (
                    "event: gateway_error\n"
                    "data: "
                    + json.dumps({"error": error.detail})
                    + "\n\n"
                )

            finally:
                open_answers -= 1
                try:
                    if turn is not None:
                        await finalize_safely(
                            turn["conversation_id"],
                            turn["assistant_message_id"],
                            acc.content,
                            status,
                            saved_stats(acc.stats()),
                            acc.reasoning,
                        )
                finally:
                    release()

        response = StreamingResponse(
            with_keepalive(generate()),
            media_type="text/event-stream",
            headers={
                "Cache-Control": "no-store",
                "X-Accel-Buffering": "no",
            },
        )

        handed_off = True
        _watch_start(started, turn, release)
        return response

    except HTTPException:
        raise

    except Exception as exc:
        raise upstream_error(exc) from None

    finally:
        if not handed_off:
            try:
                if turn is not None:
                    # failed before the answer started: never leave the turn "generating"
                    await finalize_safely(turn["conversation_id"], turn["assistant_message_id"], "", "failed", {})
            finally:
                release()
