"""Methods: recipes that worked (idea from Osaurus, MIT).

When an agent finishes a task well after a few tool steps, the order of
those steps is kept as a method. The next time the same agent gets a
similar task, the best method is shown to it as a hint ("this worked
before"). Every use is counted: methods that keep working rise, methods
that lead to failures sink and are no longer suggested.

Kept on this Mac in data/methods.json. You can switch any method off,
rename or delete it, or stop learning altogether.
"""
import json
import os
import re
import threading
import uuid
from datetime import datetime, timezone

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict, Field

from app.core.config import DATA_DIR
from app.services.model_operations import authorize

FILE = DATA_DIR / "methods.json"
MAX_METHODS = 300
MIN_STEPS = 2
MIN_SCORE = 0.5
_lock = threading.RLock()
SKIP_TOOLS = {"remember", "send_message", "delegate"}
SECRETISH = re.compile(r"(?i)pass|secret|token|key|auth|cookie")


def now():
    return datetime.now(timezone.utc).isoformat()


def load():
    with _lock:
        try:
            d = json.loads(FILE.read_text())
        except (OSError, ValueError):
            d = {}
        d = d if isinstance(d, dict) else {}
        d.setdefault("settings", {})
        d["settings"] = {"enabled": d["settings"].get("enabled", True) is not False,
                         "learn": d["settings"].get("learn", True) is not False}
        d.setdefault("methods", [])
        return d


def save(d):
    with _lock:
        FILE.parent.mkdir(parents=True, exist_ok=True)
        tmp = FILE.with_suffix(".tmp")
        tmp.write_text(json.dumps(d, ensure_ascii=False, indent=1))
        os.chmod(tmp, 0o600)
        os.replace(tmp, FILE)


def score(m):
    """Laplace smoothed success rate: 1 win of 1 = 0.67, 0 of 1 = 0.33."""
    return round((m["successes"] + 1) / (m["successes"] + m["failures"] + 2), 2)


def words(text):
    from app.services.user_memory import words as w
    return w(text or "")


def _hint(args):
    out = {}
    for k, v in (args or {}).items():
        if SECRETISH.search(str(k)):
            continue
        s = v if isinstance(v, str) else json.dumps(v, ensure_ascii=False)
        out[str(k)[:40]] = s[:120] + ("…" if len(s) > 120 else "")
        if len(out) >= 4:
            break
    return out


def recipe(task_id):
    """Successful tool steps of a task, in order: [{tool, args}]."""
    from app.agents import store
    out, last = [], None
    for s in store.steps(task_id):
        c = s["content"] if isinstance(s["content"], dict) else {}
        if s["kind"] == "action":
            last = {"tool": c.get("tool"), "args": _hint(c.get("args"))}
        elif s["kind"] == "observation" and last and c.get("tool") == last["tool"]:
            if c.get("ok") and last["tool"] not in SKIP_TOOLS:
                out.append(last)
            last = None
    return out


def _signature(agent_id, steps):
    return agent_id + ":" + ">".join(s["tool"] for s in steps)


def learn(task):
    """After a completed task: keep (or strengthen) its recipe."""
    d = load()
    if not d["settings"]["learn"] or str(task.get("tag") or "").startswith("eval:"):
        return None
    steps = recipe(task["id"])
    if len(steps) < MIN_STEPS:
        return None
    sig = _signature(task["agent_id"], steps)
    kw = sorted(words(task["input"]))[:40]
    with _lock:
        d = load()
        for m in d["methods"]:
            if m["signature"] == sig and len(set(m["keywords"]) & set(kw)) >= 2:
                m["keywords"] = sorted(set(m["keywords"]) | set(kw))[:60]
                m["learned_from"] = m.get("learned_from", 1) + 1
                m["updated_at"] = now()
                save(d)
                return m
        m = {"id": uuid.uuid4().hex[:10], "agent_id": task["agent_id"], "title": (task.get("title") or "")[:100],
             "example": (task.get("input") or "")[:300], "keywords": kw, "signature": sig, "steps": steps[:15],
             "successes": 1, "failures": 0, "uses": 0, "learned_from": 1, "enabled": True,
             "created_at": now(), "updated_at": now(), "last_used": None}
        d["methods"].append(m)
        if len(d["methods"]) > MAX_METHODS:     # drop the weakest
            d["methods"].sort(key=lambda x: (score(x), x["updated_at"]))
            d["methods"] = d["methods"][-MAX_METHODS:]
        save(d)
        return m


def suggest(agent_id, text):
    d = load()
    if not d["settings"]["enabled"]:
        return None
    kw = words(text)
    best, best_rank = None, 0.0
    for m in d["methods"]:
        if not m["enabled"] or m["agent_id"] != agent_id or score(m) < MIN_SCORE:
            continue
        overlap = len(kw & set(m["keywords"]))
        if overlap < 2:
            continue
        rank = overlap * score(m)
        if rank > best_rank:
            best, best_rank = m, rank
    return best


def block(m):
    lines = [f"{i + 1}. {s['tool']}" + (" (" + ", ".join(f"{k}={v}" for k, v in s["args"].items()) + ")"
                                        if s["args"] else "") for i, s in enumerate(m["steps"])]
    return ("\n\n[A method that worked before for a similar task "
            f"(\"{m['title']}\", worked {m['successes']} of {m['successes'] + m['failures']} times). "
            "Use it as a guide where it fits, adapt the arguments to this task, skip steps that do not apply:\n"
            + "\n".join(lines) + "]")


def used(method_id):
    with _lock:
        d = load()
        for m in d["methods"]:
            if m["id"] == method_id:
                m["uses"] += 1
                m["last_used"] = now()
        save(d)


def outcome(method_id, ok):
    with _lock:
        d = load()
        for m in d["methods"]:
            if m["id"] == method_id:
                m["successes" if ok else "failures"] += 1
                m["updated_at"] = now()
        save(d)


def method_of(task_id):
    from app.agents import store
    for s in store.steps(task_id):
        if s["kind"] == "method" and isinstance(s["content"], dict):
            return s["content"].get("id")
    return None


def after_task(task, ok):
    """Runtime hook when a task ends (never raises)."""
    try:
        mid = method_of(task["id"])
        if mid:
            outcome(mid, ok)
        if ok:
            learn(task)
    except Exception:  # noqa: BLE001
        pass


# ---- API ---------------------------------------------------------------------------

router = APIRouter(prefix="/api/v1/methods", tags=["methods"], dependencies=[Depends(authorize)])


@router.get("")
async def list_methods():
    d = load()
    items = sorted(d["methods"], key=lambda m: (-score(m), m["agent_id"]))
    return {"settings": d["settings"], "methods": [{**m, "score": score(m)} for m in items]}


class SettingsBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    enabled: bool | None = None
    learn: bool | None = None


@router.put("/settings")
async def put_settings(body: SettingsBody):
    with _lock:
        d = load()
        d["settings"].update({k: v for k, v in body.model_dump().items() if v is not None})
        save(d)
    return await list_methods()


class MethodPatch(BaseModel):
    model_config = ConfigDict(extra="forbid")
    enabled: bool | None = None
    title: str | None = Field(default=None, min_length=1, max_length=100)


@router.patch("/{mid}")
async def patch_method(mid: str, body: MethodPatch):
    with _lock:
        d = load()
        m = next((x for x in d["methods"] if x["id"] == mid), None)
        if m is None:
            raise HTTPException(404, "Method not found")
        m.update({k: v for k, v in body.model_dump().items() if v is not None})
        save(d)
    return {**m, "score": score(m)}


@router.delete("/{mid}", status_code=204)
async def delete_method(mid: str):
    with _lock:
        d = load()
        before = len(d["methods"])
        d["methods"] = [x for x in d["methods"] if x["id"] != mid]
        if len(d["methods"]) == before:
            raise HTTPException(404, "Method not found")
        save(d)
