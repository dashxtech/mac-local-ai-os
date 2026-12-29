"""AI Engine live stats: prefill and decode speed, time to first token,
speculative decoding, every engine metric, and the other local engines.

Speeds come from your real answers: every chat that went through a local
engine stores its prompt tokens, answer tokens, time to first token and
decode speed. Prefill speed = prompt tokens / time to first token.
Speculative decoding numbers come from the engine's own /metrics when it
publishes them (names with draft / spec / accept), so they show up as soon
as the engine exposes them.
"""
import json
import re
import time
from datetime import datetime, timedelta, timezone

from fastapi import APIRouter, Depends, Request

from app.services.model_operations import authorize

router = APIRouter(prefix="/api/v1/engine", tags=["engine"], dependencies=[Depends(authorize)])

SPEC_RE = re.compile(r"(spec|draft|accept|reject|propos|verify)", re.I)
GROUPS = [("Speculative decoding", SPEC_RE), ("Scheduler", re.compile(r"scheduler", re.I)),
          ("Requests", re.compile(r"request|frontend", re.I)), ("Tokens", re.compile(r"token|throughput|prefill|decode", re.I)),
          ("Memory", re.compile(r"memory|cache|bytes", re.I)), ("GPU", re.compile(r"metal|gpu", re.I))]


def group_of(name):
    for label, rx in GROUPS:
        if rx.search(name):
            return label
    return "Other"


def speculative(metrics):
    """Acceptance rate from counters such as *_accepted_tokens_total and
    *_draft(ed)/proposed_tokens_total, if the engine has them."""
    spec = {k: v for k, v in metrics.items() if SPEC_RE.search(k) and v is not None}
    if not spec:
        return None
    accepted = sum(v for k, v in spec.items() if re.search(r"accept", k, re.I) and not re.search(r"rate|ratio", k, re.I))
    proposed = sum(v for k, v in spec.items() if re.search(r"(draft|propos)", k, re.I)
                   and re.search(r"total|count|tokens", k, re.I) and not re.search(r"accept|reject|rate|ratio", k, re.I))
    rate = next((v for k, v in spec.items() if re.search(r"accept.*(rate|ratio)|(rate|ratio).*accept", k, re.I)), None)
    if rate is None and proposed:
        rate = accepted / proposed
    if rate is not None and rate > 1.5:      # some engines report percent
        rate /= 100
    return {"acceptance": round(rate, 4) if rate is not None else None,
            "accepted": accepted or None, "proposed": proposed or None, "metrics": spec}


async def recent_speeds(limit=40, hours=24):
    from app.services.conversation_store import database
    since = (datetime.now(timezone.utc) - timedelta(hours=hours)).isoformat()
    rows = []
    async with database() as db:
        async with db.execute(
                "SELECT provider, model, stats_json, created_at FROM messages WHERE role='assistant' "
                "AND status='complete' AND created_at >= ? ORDER BY created_at DESC LIMIT 400", (since,)) as cur:
            async for r in cur:
                rows.append(dict(r))
    out = []
    for r in rows:
        p = r["provider"] or ""
        if p in ("claude_code", "codex", "gemini_cli", "antigravity", "grok") or p.startswith("conn:") and not local_conn(p):
            continue
        try:
            s = json.loads(r["stats_json"] or "{}")
        except ValueError:
            continue
        ttft, pt, speed, tokens = s.get("ttft"), s.get("prompt_tokens"), s.get("speed"), s.get("tokens")
        if not (speed or (ttft and pt)):
            continue
        out.append({"at": r["created_at"], "provider": p, "model": r["model"], "ttft": ttft,
                    "prompt_tokens": pt, "tokens": tokens, "decode": speed,
                    "prefill": round(pt / ttft, 1) if pt and ttft and ttft > 0.01 else None})
        if len(out) >= limit:
            break
    return out


def local_conn(pid):
    try:
        from app.services import connections
        c = connections.find(pid.split(":", 1)[1])
        return bool(c and c.get("local"))
    except Exception:  # noqa: BLE001
        return False


def avg(vals):
    vals = [v for v in vals if isinstance(v, (int, float))]
    return round(sum(vals) / len(vals), 2) if vals else None


async def local_engines():
    """Other engines on this Mac or your LAN (Ollama, LM Studio, nodes...)."""
    import asyncio
    try:
        from app.services import connections
        provs = [p for p in connections.all_providers() if p.local and p.conn.get("enabled", True)]
    except Exception:  # noqa: BLE001
        return []

    async def one(p):
        try:
            r = await asyncio.wait_for(p.health(), 8)
        except Exception as exc:  # noqa: BLE001
            r = {"ok": False, "error": type(exc).__name__}
        return {"id": p.id, "name": p.name, "ok": bool(r.get("ok")), "models": r.get("models"),
                "latency_ms": r.get("latency_ms"), "error": r.get("error")}
    return list(await asyncio.gather(*(one(p) for p in provs)))


@router.get("/stats")
async def stats(request: Request):
    native = getattr(request.app.state, "native", None)
    splash = {}
    if native is not None:
        rec = native.snapshot().get("splash") or {}
        splash = rec.get("data") or {}
    metrics = splash.get("metrics") or {}
    runs = await recent_speeds()
    hour_ago = (datetime.now(timezone.utc) - timedelta(hours=1)).isoformat()
    last_hour = [r for r in runs if r["at"] >= hour_ago]
    pick = last_hour or runs[:10]
    summary = {"decode": avg(r["decode"] for r in pick), "prefill": avg(r["prefill"] for r in pick),
               "ttft": avg(r["ttft"] for r in pick), "samples": len(pick),
               "window": "last hour" if last_hour else "last answers",
               "best_decode": max((r["decode"] for r in runs if r["decode"]), default=None)}
    live = {k: metrics.get(f"splash_scheduler_{k}") for k in ("prefilling", "decoding", "queued", "waiting_resources")}
    grouped = {}
    for k, v in sorted(metrics.items()):
        grouped.setdefault(group_of(k), []).append({"name": k, "value": v})
    engines = await local_engines()
    return {"summary": summary, "recent": runs[:30], "live": live,
            "speculative": speculative(metrics), "metrics": grouped, "engines": engines,
            "updated": time.time()}
