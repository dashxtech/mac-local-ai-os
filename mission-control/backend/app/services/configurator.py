"""Change app settings from a chat, with your OK and an undo (idea from Osaurus, MIT).

"Turn off learning in memory", "use Codex for the Supervisor", "wyłącz
powiadomienia macOS": a LOCAL model maps the request to settings from a fixed
list below. Nothing changes until you approve the card in the app; every
applied change is kept in a history with its old values, so it can be undone.

Only these settings can be changed this way. Users, passwords, LAN and remote
access, the vault and connections are never on the list.
"""
import json
import logging
import os
import re
import threading
import uuid
from datetime import datetime, timezone

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field

from app.core.config import DATA_DIR
from app.services import audit_log
from app.services.model_operations import authorize

log = logging.getLogger("local_ai.configurator")

FILE = DATA_DIR / "config-changes.json"
MAX_HISTORY = 300
JUDGE = None              # tests: async fn(messages) -> text
_lock = threading.RLock()

# Words that make a message worth asking the local model about (EN + PL).
INTENT_RE = re.compile(
    r"\b(turn\s+(on|off)|switch\s+(on|off|to)|enable|disable|set|change|use|make|stop|start|mute|unmute|"
    r"włącz|wlacz|wyłącz|wylacz|ustaw|zmień|zmien|przełącz|przelacz|przestaw|użyj|uzyj|niech|zatrzymaj)\w*",
    re.I)


def now():
    return datetime.now(timezone.utc).isoformat()


# ---- the list of settings ------------------------------------------------------

def _providers():
    out = {"splash": "Local model (Splash)"}
    try:
        from app.providers.cli import CLI_PROVIDERS
        out.update({pid: p.name for pid, p in CLI_PROVIDERS.items()})
    except Exception:  # noqa: BLE001
        pass
    try:
        from app.services import connections
        for p in connections.all_providers():
            out[p.id] = p.name
    except Exception:  # noqa: BLE001
        pass
    return out


def _masking(key):
    from app.services import masking
    return (lambda: masking.load()[key], lambda v: masking.save({key: v}))


def _mask_cat(cat):
    from app.services import masking
    return (lambda: masking.load()["categories"][cat], lambda v: masking.save({"categories": {cat: v}}))


def _router(key):
    from app.services import router
    def put(v):
        s = router.load_settings()
        s[key] = v
        router.save_settings(s)
    return (lambda: router.load_settings()[key], put)


def _memory(key):
    from app.services import user_memory
    def put(v):
        with user_memory._lock:
            d = user_memory.load()
            d["settings"][key] = v
            user_memory.save(d)
    return (lambda: user_memory.load()["settings"][key], put)


def _notify(key):
    from app.workflows import notify
    def put(v):
        s = notify.settings()
        s[key] = v
        notify.save_settings(s)
    return (lambda: notify.settings()[key], put)


def _telegram(key):
    from app.services import telegram
    def put(v):
        s = telegram.settings()
        s[key] = v
        telegram.save_settings(s)
    return (lambda: telegram.settings()[key], put)


def _discord(key):
    from app.services import discord
    def put(v):
        s = discord.settings()
        s[key] = v
        discord.save_settings(s)
    return (lambda: discord.settings()[key], put)


def _channel(module, key):
    def mod():
        import importlib
        return importlib.import_module(f"app.services.{module}")

    def put(v):
        s = mod().settings()
        s[key] = v
        mod().save_settings(s)
    return (lambda: mod().settings()[key], put)


def _voice(key):
    from app.services import voice
    return (lambda: voice.settings()[key], lambda v: voice.save_settings({key: v}))


def _currency():
    from app.usage import currency
    return (lambda: currency.settings()["display"], lambda v: currency.save(display=v))


def S(key, label, group, kind, getset, choices=None, careful=None, lo=None, hi=None):
    """careful: the value that weakens privacy, security or costs money."""
    return {"key": key, "label": label, "group": group, "type": kind, "choices": choices,
            "get": getset[0], "set": getset[1], "careful": careful, "min": lo, "max": hi}


def catalog():
    items = []
    try:
        from app.services import masking
        items += [
            S("masking.enabled", "Mask private data before cloud engines", "Privacy", "bool", _masking("enabled"), careful=False),
            S("masking.review", "Check before sending to the cloud", "Privacy", "choice", _masking("review"),
              {"off": "off", "found": "when something private was found", "always": "always"}),
            S("masking.fail_closed", "Send nothing when the smart privacy check fails", "Privacy", "bool",
              _masking("fail_closed"), careful=False),
        ]
        for cat, label in masking.CATEGORIES.items():
            items.append(S(f"masking.{cat}", f"Mask: {label}", "Privacy", "bool", _mask_cat(cat),
                           careful=False if cat in ("secrets", "network", "keys") else None))
    except Exception:  # noqa: BLE001
        pass
    items += [
        S("router.prefer_local", "Prefer the local model in Auto", "Routing", "bool", _router("prefer_local")),
        S("router.allow_cloud_auto", "Let Auto use paid cloud APIs", "Routing", "bool", _router("allow_cloud_auto"), careful=True),
        S("router.always_supervisor", "Every Hub ask becomes a Supervisor job", "Routing", "bool", _router("always_supervisor")),
        S("memory.enabled", "Use memory about me in answers", "Memory", "bool", _memory("enabled")),
        S("memory.learn", "Learn facts from my messages (local model)", "Memory", "bool", _memory("learn")),
        S("memory.cloud", "Give memory to cloud engines (masked)", "Memory", "bool", _memory("cloud"), careful=True),
        S("memory.episodes", "Remember earlier conversations", "Memory", "bool", _memory("episodes")),
        S("notify.macos", "macOS notification banners", "Notifications", "bool", _notify("macos")),
        S("notify.approvals", "Notify when something waits for my OK", "Notifications", "bool", _notify("approvals")),
        S("notify.min_level", "Send to chat apps and email from level", "Notifications", "choice", _notify("min_level"),
          {"info": "info", "warning": "warning", "error": "error"}),
        S("telegram.enabled", "Telegram bot", "Telegram", "bool", _telegram("enabled")),
        S("telegram.notify", "Send notifications to Telegram", "Telegram", "bool", _telegram("notify")),
        S("telegram.engine", "Engine for Telegram chats", "Telegram", "choice", _telegram("engine"),
          {"auto": "Auto", **_providers()}),
        S("telegram.masking", "Masking for Telegram chats", "Telegram", "choice", _telegram("masking"),
          {"default": "default", "full": "also IPs and hosts", "off": "off"}, careful="off"),
        S("discord.enabled", "Discord bot", "Discord", "bool", _discord("enabled")),
        S("discord.notify", "Send notifications to Discord", "Discord", "bool", _discord("notify")),
        S("discord.engine", "Engine for Discord chats", "Discord", "choice", _discord("engine"),
          {"auto": "Auto", **_providers()}),
        S("discord.masking", "Masking for Discord chats", "Discord", "choice", _discord("masking"),
          {"default": "default", "full": "also IPs and hosts", "off": "off"}, careful="off"),
        S("imessage.notify", "Send notifications to iMessage", "iMessage", "bool", _channel("imessage", "notify")),
        S("imessage.engine", "Engine for iMessage chats", "iMessage", "choice", _channel("imessage", "engine"),
          {"auto": "Auto", **_providers()}),
        S("imessage.masking", "Masking for iMessage chats", "iMessage", "choice", _channel("imessage", "masking"),
          {"default": "default", "full": "also IPs and hosts", "off": "off"}, careful="off"),
        S("whatsapp.notify", "Send notifications to WhatsApp", "WhatsApp", "bool", _channel("whatsapp", "notify")),
        S("whatsapp.engine", "Engine for WhatsApp chats", "WhatsApp", "choice", _channel("whatsapp", "engine"),
          {"auto": "Auto", **_providers()}),
        S("whatsapp.masking", "Masking for WhatsApp chats", "WhatsApp", "choice", _channel("whatsapp", "masking"),
          {"default": "default", "full": "also IPs and hosts", "off": "off"}, careful="off"),
        S("voice.speech", "Voice for read aloud and Talk", "Voice", "choice", _voice("speech"),
          {"natural": "natural voices", "system": "macOS voice"}),
        S("voice.speed", "Speaking speed", "Voice", "number", _voice("speed"), lo=0.7, hi=1.4),
        S("currency.display", "Currency for costs", "Usage", "choice", _currency(),
          {c: c for c in __import__("app.usage.currency", fromlist=["COMMON"]).COMMON}),
    ]
    provs = _providers()
    try:
        from app.agents import llm as agent_llm
        from app.agents import store as astore
        agent_provs = {pid: name for pid, name in provs.items() if not agent_llm.chat_only(pid)}
        for a in astore.list_agents():
            aid = a["id"]

            def get_field(f, aid=aid):
                return lambda: (astore.get_agent(aid) or {}).get(f)

            def set_field(f, aid=aid):
                def put(v):
                    cur = astore.get_agent(aid)
                    if cur is None:
                        raise ValueError("agent not found")
                    astore.save_agent({**cur, f: v})
                return put
            items += [
                S(f"agent.{aid}.enabled", f"Agent {a['name']}: on", "Agents", "bool",
                  (lambda aid=aid: bool((astore.get_agent(aid) or {}).get("enabled")), set_field("enabled"))),
                S(f"agent.{aid}.provider", f"Agent {a['name']}: engine", "Agents", "choice",
                  (get_field("provider"), set_field("provider")), agent_provs),
                S(f"agent.{aid}.model", f"Agent {a['name']}: model name", "Agents", "text",
                  (get_field("model"), set_field("model"))),
            ]
    except Exception:  # noqa: BLE001
        pass
    try:
        from app.services import automations
        for au in automations.load()["automations"]:
            def put(v, aid=au["id"]):
                cur = automations.get(aid)
                if cur is None:
                    raise ValueError("automation not found")
                cur["enabled"] = v
                automations.put(cur)
            items.append(S(f"automation.{au['id']}.enabled", f"Automation {au['name']}: on", "Automations", "bool",
                           (lambda aid=au["id"]: bool((automations.get(aid) or {}).get("enabled")), put)))
    except Exception:  # noqa: BLE001
        pass
    try:
        from app.workflows import store as wstore
        from app.workflows.engine import engine as wengine
        for w in wstore.q("SELECT id, name FROM workflows ORDER BY name"):
            def put(v, wid=w["id"]):
                wstore.update("workflows", {"id": wid}, {"enabled": v, "updated_at": wstore.now()})
                wengine.reschedule(wid)
            items.append(S(f"workflow.{w['id']}.enabled", f"Workflow {w['name']}: on", "Workflows", "bool",
                           (lambda wid=w["id"]: bool((wstore.q1("SELECT enabled FROM workflows WHERE id=?", (wid,))
                                                      or {}).get("enabled")), put)))
    except Exception:  # noqa: BLE001
        pass
    return {i["key"]: i for i in items}


def public(item, with_value=True):
    out = {k: item[k] for k in ("key", "label", "group", "type", "choices", "careful", "min", "max")}
    if with_value:
        try:
            out["value"] = item["get"]()
        except Exception:  # noqa: BLE001
            out["value"] = None
    return out


def coerce(item, value):
    t = item["type"]
    if t == "bool":
        if isinstance(value, bool):
            return value
        s = str(value).strip().lower()
        if s in ("true", "on", "yes", "1", "enabled", "włącz", "tak"):
            return True
        if s in ("false", "off", "no", "0", "disabled", "wyłącz", "nie"):
            return False
        raise ValueError(f"{item['label']}: on or off")
    if t == "choice":
        choices = item["choices"] or {}
        if value in choices:
            return value
        low = str(value).strip().lower()
        for k, label in choices.items():
            if low in (k.lower(), str(label).lower()):
                return k
        raise ValueError(f"{item['label']}: one of {', '.join(choices)}")
    if t == "number":
        v = float(value)
        if item["min"] is not None and not item["min"] <= v <= item["max"]:
            raise ValueError(f"{item['label']}: between {item['min']} and {item['max']}")
        return round(v, 2)
    v = str(value).strip()
    if not v or len(v) > 120:
        raise ValueError(f"{item['label']}: 1 to 120 characters")
    return v


def is_careful(item, value):
    c = item["careful"]
    return c is not None and c == value


# ---- history ------------------------------------------------------------------

def history():
    try:
        d = json.loads(FILE.read_text())
        return d if isinstance(d, list) else []
    except (OSError, ValueError):
        return []


def _save(items):
    FILE.parent.mkdir(parents=True, exist_ok=True)
    tmp = FILE.with_suffix(".tmp")
    tmp.write_text(json.dumps(items[-MAX_HISTORY:], ensure_ascii=False, indent=1))
    os.chmod(tmp, 0o600)
    os.replace(tmp, FILE)


def _put(entry):
    with _lock:
        items = [e for e in history() if e["id"] != entry["id"]] + [entry]
        _save(items)
    return entry


def get(cid):
    return next((e for e in history() if e["id"] == cid), None)


def propose(changes, request_text="", source="app", by="local"):
    """changes: [{key, value}] -> a pending proposal (validated, no-ops dropped)."""
    cat = catalog()
    rows, errors = [], []
    for ch in changes[:10]:
        item = cat.get(str(ch.get("key") or ""))
        if item is None:
            errors.append(f"unknown setting {ch.get('key')}")
            continue
        try:
            new = coerce(item, ch.get("value"))
            old = item["get"]()
        except Exception as exc:  # noqa: BLE001
            errors.append(str(exc))
            continue
        if old == new:
            continue
        rows.append({"key": item["key"], "label": item["label"], "group": item["group"], "old": old, "new": new,
                     "careful": is_careful(item, new),
                     "show_old": item["choices"].get(old, old) if item["choices"] else old,
                     "show_new": item["choices"].get(new, new) if item["choices"] else new})
    if not rows:
        return None, errors
    entry = {"id": uuid.uuid4().hex[:12], "status": "pending", "created_at": now(), "source": source,
             "request": (request_text or "")[:500], "changes": rows, "by": by}
    return _put(entry), errors


def apply(cid, by="local"):
    e = get(cid)
    if e is None or e["status"] != "pending":
        return None
    cat = catalog()
    done = []
    try:
        for row in e["changes"]:
            item = cat.get(row["key"])
            if item is None:
                raise ValueError(f"{row['label']} no longer exists")
            row["old"] = item["get"]()           # what it really was right before
            item["set"](row["new"])
            done.append(row)
    except Exception as exc:  # noqa: BLE001
        for row in reversed(done):               # all or nothing
            try:
                cat[row["key"]]["set"](row["old"])
            except Exception:  # noqa: BLE001
                pass
        e.update(status="failed", error=str(exc)[:300], decided_at=now(), decided_by=by)
        return _put(e)
    e.update(status="applied", decided_at=now(), decided_by=by)
    audit_log.record("settings.from_chat", {"change": cid, "keys": [r["key"] for r in e["changes"]], "by": by})
    return _put(e)


def reject(cid, by="local"):
    e = get(cid)
    if e is None or e["status"] != "pending":
        return None
    e.update(status="rejected", decided_at=now(), decided_by=by)
    return _put(e)


def undo(cid, by="local"):
    """Puts the old values back. A setting changed again since then is left
    alone (and listed), so an undo never overwrites a newer choice."""
    e = get(cid)
    if e is None or e["status"] != "applied":
        return None
    cat = catalog()
    skipped = []
    for row in e["changes"]:
        item = cat.get(row["key"])
        try:
            if item is None or item["get"]() != row["new"]:
                skipped.append(row["label"])
                continue
            item["set"](row["old"])
        except Exception:  # noqa: BLE001
            skipped.append(row["label"])
    e.update(status="undone", undone_at=now(), undone_by=by, skipped=skipped)
    audit_log.record("settings.undo", {"change": cid, "by": by, "skipped": len(skipped)})
    return _put(e)


# ---- understanding the request (local model) -------------------------------------

PROMPT = (
    "You map a user's request to settings of the Mac Local AI OS app. Below is the full list of settings "
    "(key | what it is | type and allowed values | current value). If the message asks to CHANGE one or more "
    "of these settings now, answer {\"changes\": [{\"key\": \"...\", \"value\": ...}]} using only keys from "
    "the list and allowed values (true/false for on/off). If the message only asks a question, talks about "
    "something else, or is about another app or device, answer {\"changes\": []}. Answer with JSON only.")


def describe(cat):
    lines = []
    for item in cat.values():
        if item["type"] == "choice":
            kind = "one of: " + ", ".join(f"{k} ({v})" if str(v) != k else k for k, v in (item["choices"] or {}).items())
        elif item["type"] == "number":
            kind = f"number {item['min']}-{item['max']}"
        else:
            kind = item["type"]
        try:
            val = item["get"]()
        except Exception:  # noqa: BLE001
            val = None
        lines.append(f"{item['key']} | {item['label']} | {kind} | {json.dumps(val)}")
    return "\n".join(lines)


def looks_like_request(text):
    t = (text or "").strip()
    return 3 <= len(t) <= 600 and bool(INTENT_RE.search(t)) and "\n\n" not in t


async def _judge():
    if JUDGE is not None:
        return JUDGE, (lambda: None)
    from app.services.ai_gateway import research_judge
    return await research_judge(None, None, False)


async def detect(text, source="app", by="local"):
    """A pending proposal when the message asks to change settings, else None.
    Uses the local model only; when none is ready, nothing is detected."""
    if not looks_like_request(text):
        return None
    import asyncio
    cat = catalog()
    judge, release = await _judge()
    if judge is None:
        return None
    try:
        out = await asyncio.wait_for(judge([
            {"role": "system", "content": PROMPT + "\n\nSETTINGS:\n" + describe(cat)},
            {"role": "user", "content": text.strip()}]), 45)
    except Exception:  # noqa: BLE001
        log.info("configurator: local model did not answer", exc_info=True)
        return None
    finally:
        release()
    out = re.sub(r"(?s)<think>.*?</think>", "", out or "")
    m = re.search(r"\{.*\}", out, re.S)
    try:
        changes = json.loads(m.group(0)).get("changes") if m else []
    except ValueError:
        changes = []
    if not isinstance(changes, list) or not changes:
        return None
    entry, _errors = propose([c for c in changes if isinstance(c, dict)], text, source, by)
    return entry


# ---- API -------------------------------------------------------------------------

router = APIRouter(prefix="/api/v1/configurator", tags=["configurator"], dependencies=[Depends(authorize)])


def who(request):
    return (getattr(request.state, "principal", None) or {}).get("user", "local")


def admin(request):
    p = getattr(request.state, "principal", None) or {}
    if p.get("role") != "admin":
        raise HTTPException(403, "Only an admin can change settings")


@router.get("")
async def overview():
    return {"settings": [public(i) for i in catalog().values()], "history": history()[::-1][:100],
            "pending": [e for e in history() if e["status"] == "pending"][::-1]}


class DetectBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    text: str = Field(max_length=2000)
    source: str = Field(default="app", max_length=20)


@router.post("/detect")
async def detect_api(body: DetectBody, request: Request):
    entry = await detect(body.text, body.source if body.source in ("app", "hub", "ask") else "app", who(request))
    return {"proposal": entry}


class ProposeBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    changes: list[dict] = Field(min_length=1, max_length=10)
    note: str = Field(default="", max_length=500)


@router.post("/propose")
async def propose_api(body: ProposeBody, request: Request):
    entry, errors = propose(body.changes, body.note, "app", who(request))
    if entry is None:
        raise HTTPException(422, "; ".join(errors) or "Nothing would change")
    return entry


def _or(entry, what):
    if entry is None:
        raise HTTPException(409, f"This change cannot be {what} (not found or already decided)")
    return entry


@router.post("/{cid}/apply")
async def apply_api(cid: str, request: Request):
    admin(request)
    return _or(apply(cid, who(request)), "applied")


@router.post("/{cid}/reject")
async def reject_api(cid: str, request: Request):
    return _or(reject(cid, who(request)), "rejected")


@router.post("/{cid}/undo")
async def undo_api(cid: str, request: Request):
    admin(request)
    return _or(undo(cid, who(request)), "undone")
