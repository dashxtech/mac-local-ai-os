"""LLM calls for agents, through the same providers and policies as
Ask AI (Splash, Claude Code, Codex, connections)."""
import asyncio
import base64
import re
import time
from pathlib import Path

from fastapi import HTTPException

from app.providers import retired
from app.providers.cli import CLI_PROVIDERS, MODEL_RE
from app.providers.splash import splash
from app.services import ai_gateway, audit_log, policies
from app.services import connections as connection_store
from app.services import router as routing
from app.services import masking

SPLASH_WAIT = 600  # seconds to wait for a busy local model


class LLMError(Exception):
    pass


CHAT_ONLY_NOTE = ("Antigravity CLI answers in chats only: Google's terms may not allow it as the model behind "
                  "agents, workflows or automations. Choose another engine here.")


def chat_only(provider_id):
    """Engines that may answer a chat but not run agents, workflows or automations."""
    if provider_id in CLI_PROVIDERS:
        return CLI_PROVIDERS[provider_id].chat_only
    if str(provider_id or "").startswith("conn:"):
        conn = connection_store.find(provider_id[5:]) or {}
        # the same program added by hand as a command-line connection
        agy = CLI_PROVIDERS["antigravity"]
        return conn.get("type") == "cli" and Path(conn.get("command") or "").name == agy.binary and agy.chat_only
    return False


def resolve(provider_id):
    if provider_id == "splash":
        return splash, True
    if chat_only(provider_id):
        raise LLMError(CHAT_ONLY_NOTE)
    if provider_id in CLI_PROVIDERS:
        return CLI_PROVIDERS[provider_id], False
    if provider_id in retired.NAMES:
        raise LLMError(retired.NOTE)
    p = connection_store.get_provider(provider_id)
    if p is None:
        raise LLMError(f"Unknown provider {provider_id}")
    return p, p.local


async def _reserve_splash():
    deadline = time.monotonic() + SPLASH_WAIT
    while True:
        try:
            await ai_gateway.reserve_chat()
            return
        except HTTPException as exc:
            if exc.status_code != 409 or time.monotonic() > deadline:
                raise LLMError(f"Local model: {exc.detail}")
            await asyncio.sleep(2)


def _is_local(provider_id):
    if provider_id == "splash":
        return True
    if provider_id in CLI_PROVIDERS:
        return False
    p = connection_store.get_provider(provider_id)
    return bool(p is not None and p.local)


def local_default():
    """The local engine most agents use (the safe last resort), else Splash."""
    from app.agents import store
    counts = {}
    try:
        for a in store.list_agents():
            pid = a.get("provider") or "splash"
            if _is_local(pid):
                counts[pid] = counts.get(pid, 0) + 1
    except Exception:  # noqa: BLE001
        pass
    return max(counts, key=counts.get) if counts else "splash"


def chain(agent):
    """Main engine first, then the agent's backup engines (no duplicates).
    An agent on a cloud engine without backups falls back to the local model,
    which is always the more private choice."""
    out = [{"provider": agent.get("provider") or "splash", "model": agent.get("model") or None}]
    for f in agent.get("fallbacks") or []:
        if not isinstance(f, dict) or not f.get("provider"):
            continue
        item = {"provider": f["provider"], "model": f.get("model") or None}
        if item not in out:
            out.append(item)
    if not agent.get("fallbacks") and not str(agent.get("id", "")).startswith("workflow:"):
        try:
            if not _is_local(out[0]["provider"]):
                local = {"provider": local_default(), "model": None}
                if local not in out:
                    out.append(local)
        except Exception:  # noqa: BLE001
            pass
    return out[:5]


def _name(provider_id):
    if provider_id in CLI_PROVIDERS:
        return CLI_PROVIDERS[provider_id].name
    if provider_id in retired.NAMES:
        return retired.NAMES[provider_id]
    if provider_id == "splash":
        return "Splash"
    try:
        p = connection_store.get_provider(provider_id)
        return getattr(p, "name", None) or provider_id
    except Exception:  # noqa: BLE001
        return provider_id


def _label(opt):
    return _name(opt["provider"]) + (f" / {opt['model']}" if opt["model"] else "")


# Subscription engines (Claude Code, Codex...) that ran out of their plan limit or lost
# their sign-in are skipped for a while, so every later step goes straight to the backup
# instead of waiting for the same refusal again.
OUT_SECONDS = {"limit": 30 * 60, "subscription": 15 * 60}
OUT = {}  # provider id -> {"until": ts, "kind": ..., "reason": ...}

_LIMIT_RE = re.compile(
    r"usage limit|limit reached|hit (?:your|the) limit|rate.?limit|quota|too many requests|\b429\b|"
    r"out of (?:credits|tokens)|credit balance|weekly limit|session limit|5.hour limit|limit will reset|"
    r"resets? at|limit exceeded|exceeded (?:your|the) (?:current )?(?:quota|limit)", re.I)
_SUB_RE = re.compile(
    r"not logged in|log ?in again|please (?:log|sign) ?in|sign.?in (?:again|required|expired)|\b401\b|"
    r"unauthori[sz]ed|authenticat|invalid (?:api key|token|credentials)|token (?:has )?expired|"
    r"subscription|membership|plan (?:has )?(?:expired|ended|cancel)|payment|billing|"
    r"no longer supported|account (?:is )?(?:suspended|disabled)|forbidden|\b403\b", re.I)


def problem_kind(reason):
    """'limit' (plan/usage limit used up), 'subscription' (sign-in, plan or payment
    problem) or None (anything else, e.g. a crash or a busy engine)."""
    text = str(reason or "")
    if _LIMIT_RE.search(text):
        return "limit"
    if _SUB_RE.search(text):
        return "subscription"
    return None


KIND_TEXT = {"limit": "hit its usage limit", "subscription": "has a subscription or sign-in problem"}


def is_out(provider_id, now=None):
    item = OUT.get(provider_id)
    if not item:
        return None
    if (now or time.time()) >= item["until"]:
        OUT.pop(provider_id, None)
        return None
    return item


def mark_out(provider_id, kind, reason):
    OUT[provider_id] = {"until": time.time() + OUT_SECONDS[kind], "kind": kind, "reason": str(reason)[:300]}


def clear_out(provider_id):
    OUT.pop(provider_id, None)


async def complete(agent, messages, ctx=None):
    """Returns (text, usage dict, cost_usd). Tries the agent's backup engines
    in order when the main one fails (down, busy, refused, over budget, plan
    limit used up, subscription problem). Every attempt goes through the same
    policies, masking and budgets. ctx["engine_used"] says which engine answered."""
    ctx = ctx if ctx is not None else {}
    options = chain(agent)
    # Skip engines known to be out of their plan limit, unless nothing else is left.
    skipped = [(o, is_out(o["provider"])) for o in options]
    ready = [o for o, out in skipped if not out]
    if ready and len(ready) < len(options):
        notes = [f"{_label(o)}: skipped, it {KIND_TEXT[out['kind']]} (tried again after "
                 + time.strftime("%H:%M", time.localtime(out["until"])) + ")"
                 for o, out in skipped if out]
        options = ready
    else:
        notes = []
    errors = []
    kinds = []
    for i, opt in enumerate(options):
        try:
            result = await _attempt({**agent, **opt}, messages, ctx)
        except Exception as exc:  # noqa: BLE001
            reason = str(exc) or exc.__class__.__name__
            kind = problem_kind(reason) if opt["provider"] in CLI_PROVIDERS or not _is_local(opt["provider"]) else None
            if kind:
                mark_out(opt["provider"], kind, reason)
            if len(options) == 1 and not notes:
                if isinstance(exc, LLMError):
                    raise
                raise LLMError(f"{_label(opt)}: {reason}"[:600]) from exc
            errors.append(f"{_label(opt)}: {reason}"[:400])
            kinds.append(kind)
            if i + 1 < len(options):
                audit_log.record("agent.fallback", {"agent": agent.get("id"), "task": ctx.get("task_id"),
                                                    "from": _label(opt), "to": _label(options[i + 1]),
                                                    "reason": reason[:300], "kind": kind})
            continue
        if opt["provider"] in OUT:
            clear_out(opt["provider"])
        ctx["engine_used"] = {"provider": opt["provider"], "model": opt["model"], "label": _label(opt),
                              "main": opt == chain(agent)[0]}
        if i or notes:
            ctx["fallback_used"] = {"provider": opt["provider"], "model": opt["model"], "label": _label(opt),
                                    "main": _label(chain(agent)[0]),
                                    "kind": next((k for k in kinds if k), None) or (
                                        next((out["kind"] for _, out in skipped if out), None) if notes else None),
                                    "failed": notes + errors[:]}
        return result
    raise LLMError("All engines failed. " + " | ".join(notes + errors))


async def _attempt(agent, messages, ctx):
    from app.usage import budgets, ledger
    provider_id = agent.get("provider") or "splash"
    try:
        budgets.check(agent_id=ctx.get("agent_id", agent.get("id")), project=ctx.get("project"), provider=provider_id)
    except budgets.BudgetExceeded as exc:
        raise LLMError(str(exc))
    meta = {}
    started = time.time()
    ok = False
    try:
        result = await _complete(agent, messages, meta, ctx)
        ok = True
        return result
    finally:
        if meta.get("model"):
            usage = result[1] if ok else {}
            try:
                ledger.record(ctx.get("source", "agent"), provider_id, meta["model"], meta["local"], usage,
                              time.time() - started, result[2] if ok else 0.0,
                              agent_id=ctx.get("agent_id", None if str(agent.get("id", "")).startswith("workflow:") else agent.get("id")),
                              task_id=ctx.get("task_id"), workflow_id=ctx.get("workflow_id"),
                              project=ctx.get("project"), ok=ok, start=started)
            except Exception:  # noqa: BLE001 - accounting must never break a task
                pass


async def _complete(agent, messages, meta, ctx=None):
    ctx = ctx or {}
    provider_id = agent.get("provider") or "splash"
    source, local = resolve(provider_id)

    ok, reason = policies.allowed(provider_id, local)
    if not ok:
        raise LLMError(f"Provider blocked: {reason}")

    masker = None
    if not local:
        agent_id = ctx.get("agent_id") or agent.get("id")
        if ctx.get("task_id"):
            masker = masking.for_task(ctx["task_id"], agent_id, ctx.get("masking"))
        else:
            masker = masking.for_cloud(agent_id, ctx.get("masking"))
        if masker is not None:
            before = masker.total()
            messages = masker.mask_messages(messages)
            meta["masked"] = masker.summary()
            meta["masked_new"] = masker.total() - before
        meta["masking"] = "on" if masker is not None else "off"
        ctx["mask_report"] = {"active": masker is not None, "mode": ctx.get("masking") or "default",
                              "new": meta.get("masked_new", 0),
                              **(masker.summary() if masker else {"total": 0, "by_category": {}})}
        text = "\n".join(m["content"] for m in messages if isinstance(m.get("content"), str))
        findings = routing.sensitive_findings(text)
        if findings:
            raise LLMError("Sensitive data detected (" + ", ".join(findings)
                           + "); this agent uses a cloud provider. "
                           "Use a local provider for this task.")
        if policies.load().audit_cloud_chats:
            audit_log.record("cloud.chat", {"provider": provider_id,
                                            "agent": agent["id"], "chars": len(text),
                                            "masked": masker.total() if masker else None})

    if hasattr(source, "available") and not source.available():
        raise LLMError(f"{source.name} is not available")

    models = await source.models()
    ids = [m["id"] for m in models]
    model = agent.get("model") or (getattr(source, "conn", {}) or {}).get("default_model") \
        or (ids[0] if ids else None)
    custom_cli = provider_id in CLI_PROVIDERS and model and MODEL_RE.fullmatch(model)
    if not model or (ids and model not in ids and not custom_cli):
        raise LLMError(f"Model {model} not available on {source.name}")
    meta.update(model=model, local=local)

    payload = {"model": model, "messages": messages,
               "temperature": agent.get("temperature", 0.3),
               "max_tokens": agent.get("max_tokens", 4096), "stream": False}
    effort = {"on": "high", "off": "none"}.get(agent.get("reasoning"), agent.get("reasoning"))
    if effort and effort != "auto":
        payload["reasoning_effort"] = effort

    if masker is not None:
        text, usage, cost = await _call(source, provider_id, messages, model, payload, ctx.get("picture"))
        return masker.unmask(text), usage, cost
    return await _call(source, provider_id, messages, model, payload, ctx.get("picture"))


async def _call(source, provider_id, messages, model, payload, picture=None):
    """picture: one JPEG (bytes) that goes with the last message."""
    if picture and provider_id not in CLI_PROVIDERS:
        url = "data:image/jpeg;base64," + base64.b64encode(picture).decode()
        last = messages[-1]
        payload = {**payload, "messages": [*messages[:-1], {**last, "content": [
            {"type": "text", "text": last["content"]}, {"type": "image_url", "image_url": {"url": url}}]}]}
    if source is splash:
        await _reserve_splash()
        try:
            result = await splash.completion(payload)
        finally:
            ai_gateway.release_chat()
        return _from_completion(result)

    if provider_id in CLI_PROVIDERS:
        lock = ai_gateway.cli_locks[provider_id]
        async with lock:
            extra = {"images": [("image/jpeg", picture)]} if picture else {}
            return await _from_stream(source.stream(messages, model, **extra))

    if hasattr(source, "completion"):
        return _from_completion(await source.completion(payload))
    return await _from_stream(source.stream(payload))


def _from_completion(result):
    choice = (result.get("choices") or [{}])[0]
    msg = choice.get("message") or {}
    return msg.get("content") or "", result.get("usage") or {}, float(result.get("cost_usd") or 0)


async def _from_stream(gen):
    acc = ai_gateway.StreamAccumulator()
    async for line in gen:
        acc.feed(line)
    return acc.content, acc.usage, float(acc.cost or 0)
