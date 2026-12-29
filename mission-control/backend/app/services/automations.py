"""Automations: When -> Only if -> Do.

A lighter companion to workflows (idea borrowed from Osaurus, MIT):
- When: schedule (with catch-up of a missed run), a folder change (files
  must stop changing before it fires), a webhook, a new RSS/Atom item,
  something failed (workflow, agent task, service, backup), an app opened
  on this Mac, or by hand.
- Only if: time window and days, text contains / does not contain,
  not more often than every N minutes.
- Do (in order): ask AI (local engine by default; cloud engines go through
  the usual policies and masking), give a task to an agent (its approvals
  stay in the app), start a workflow, notify (app + Slack/Telegram/email
  channels).
Every fire is written to a run ledger (data/automation-runs.json).
"""
import asyncio
import fnmatch
import hmac
import json
import logging
import os
import re
import secrets
import threading
import time
import uuid
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta, timezone
from pathlib import Path

import httpx
from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field

from app.core.config import DATA_DIR
from app.services import audit_log
from app.services.model_operations import authorize

log = logging.getLogger("local_ai.automations")

FILE = DATA_DIR / "automations.json"
RUNS_FILE = DATA_DIR / "automation-runs.json"
HOOK_PREFIX = "/api/v1/automations/hook/"
MAX_AUTOMATIONS = 100
MAX_RUNS = 400
TICK = 10                 # seconds between checks
LATE = 120                # a scheduled run this late counts as missed (Mac asleep / app off)
FOLDER_MAX_FILES = 5000
TEXT_EXT = {".txt", ".md", ".csv", ".json", ".log", ".yaml", ".yml", ".xml", ".html", ".py",
            ".js", ".ts", ".sh", ".conf", ".cfg", ".ini", ".eml"}

WHEN = {
    "schedule": "On a schedule",
    "folder": "A file appears or changes in a folder",
    "webhook": "A webhook is called",
    "rss": "A new item in an RSS / Atom feed",
    "failed": "Something failed",
    "app": "An app is opened on this Mac",
    "manual": "Only when I run it",
}
ONLY_IF = {
    "time": "Within hours and days",
    "contains": "Text contains",
    "not_contains": "Text does not contain",
    "cooldown": "Not more often than",
}
DO = {
    "ask_ai": "Ask AI",
    "agent": "Give a task to an agent",
    "workflow": "Start a workflow",
    "notify": "Notify me",
}

_lock = threading.RLock()
_running = {}             # automation id -> asyncio.Task
_watch = {}               # automation id -> watcher state kept in memory (folder snapshot, apps)
_hook_hits = {}           # automation id -> [timestamps] (rate limit)
_pending_failures = []    # events from notify(), consumed by the loop


def now():
    return datetime.now(timezone.utc)


def iso(dt=None):
    return (dt or now()).isoformat()


# ---- storage -----------------------------------------------------------------

def _read(path, default):
    try:
        return json.loads(path.read_text())
    except (OSError, ValueError):
        return default


def _write(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1))
    os.chmod(tmp, 0o600)
    tmp.replace(path)


def load():
    with _lock:
        d = _read(FILE, {})
        d.setdefault("automations", [])
        return d


def save(d):
    with _lock:
        _write(FILE, d)


def get(aid):
    return next((a for a in load()["automations"] if a["id"] == aid), None)


def put(a):
    with _lock:
        d = load()
        d["automations"] = [x for x in d["automations"] if x["id"] != a["id"]] + [a]
        d["automations"].sort(key=lambda x: x.get("created_at", ""))
        save(d)


def patch_state(aid, **fields):
    with _lock:
        d = load()
        for a in d["automations"]:
            if a["id"] == aid:
                a.setdefault("state", {}).update(fields)
        save(d)


def runs(aid=None, limit=100):
    items = _read(RUNS_FILE, [])
    if aid:
        items = [r for r in items if r.get("automation_id") == aid]
    return items[-limit:][::-1]


def record(run):
    with _lock:
        items = _read(RUNS_FILE, [])
        items = [r for r in items if r["id"] != run["id"]] + [run]
        _write(RUNS_FILE, items[-MAX_RUNS:])


# ---- templates ---------------------------------------------------------------

TPL = re.compile(r"\{\{\s*([a-zA-Z0-9_.]+)\s*\}\}")


def render(text, ctx):
    def one(m):
        cur = ctx
        for part in m.group(1).split("."):
            cur = cur.get(part) if isinstance(cur, dict) else None
            if cur is None:
                return ""
        return cur if isinstance(cur, str) else json.dumps(cur, ensure_ascii=False)
    return TPL.sub(one, text or "")


def event_text(event):
    parts = [str(event.get(k)) for k in ("title", "name", "summary", "error", "text", "body", "path")
             if event.get(k)]
    return "\n".join(parts)


# ---- Only if -------------------------------------------------------------------

def check_conditions(a, event, at=None):
    """Returns None when every condition holds, else the reason it was skipped."""
    from app.workflows import cron
    at = at or now()
    for c in a.get("only_if") or []:
        t = c.get("type")
        if t == "time":
            local = at.astimezone(cron.ZoneInfo(c.get("timezone") or "local"))
            days = c.get("days") or [1, 2, 3, 4, 5, 6, 7]
            if local.isoweekday() not in days:
                return "outside the chosen days"
            start, end = c.get("from") or "00:00", c.get("to") or "23:59"
            hm = local.strftime("%H:%M")
            inside = start <= hm <= end if start <= end else (hm >= start or hm <= end)
            if not inside:
                return f"outside {start}-{end}"
        elif t in ("contains", "not_contains"):
            needle = (c.get("text") or "").strip().lower()
            hay = (render(c.get("field") or "", {"event": event}) if c.get("field")
                   else event_text(event)).lower()
            words = [w.strip() for w in needle.split(",") if w.strip()]
            found = any(w in hay for w in words) if words else True
            if t == "contains" and not found:
                return f"text does not contain {needle!r}"
            if t == "not_contains" and found:
                return f"text contains {needle!r}"
        elif t == "cooldown":
            last = (a.get("state") or {}).get("last_done")
            mins = max(1, int(c.get("minutes") or 60))
            if last and at - datetime.fromisoformat(last) < timedelta(minutes=mins):
                return f"ran less than {mins} min ago"
    return None


# ---- Do ------------------------------------------------------------------------

async def do_step(a, step, ctx, run_id):
    from app.workflows.notify import notify
    t = step.get("type")
    if t == "notify":
        title = render(step.get("title") or a["name"], ctx)[:200]
        body = render(step.get("body") or "{{result}}", ctx)[:4000]
        notify(title, body, step.get("level") or "info", "automation", "automations")
        return title
    if t == "ask_ai":
        from app.agents.llm import LLMError, complete, local_default
        provider = step.get("provider") or local_default()
        pseudo = {"id": f"automation:{a['id']}", "provider": provider, "model": step.get("model") or None,
                  "temperature": 0.3, "max_tokens": 2048, "reasoning": "auto"}
        prompt = render(step.get("prompt") or "", ctx)
        if not prompt.strip():
            raise RuntimeError("the prompt is empty")
        msgs = [{"role": "system", "content": "You run inside an automation of Mac Local AI OS. "
                 "Answer briefly and to the point. Today is " + now().strftime("%A %Y-%m-%d") + "."},
                {"role": "user", "content": prompt[:60_000]}]
        try:
            text, _usage, _cost = await complete(pseudo, msgs, {"source": "automation", "agent_id": None})
        except LLMError as exc:
            raise RuntimeError(str(exc)) from exc
        return re.sub(r"(?s)<think>.*?</think>", "", text).strip()
    if t == "agent":
        from app.agents import store as astore, tools
        from app.agents.runtime import runtime
        agent = astore.get_agent(step.get("agent_id") or "")
        if agent is None or not agent["enabled"]:
            raise RuntimeError("agent not found or switched off")
        ws = agent["workspace"] or str(tools.default_workspace(agent["id"]))
        task = astore.create_task(agent["id"], render(step.get("prompt") or "", ctx), a["name"],
                                  workspace=ws, tag=f"automation:{a['id']}",
                                  created_by=f"automation:{run_id}")
        runtime.notify()
        if not step.get("wait", True):
            return f"task {task['id']} queued"
        deadline = time.monotonic() + 3600
        while time.monotonic() < deadline:
            cur = astore.get_task(task["id"])
            if cur is None:
                raise RuntimeError("the agent task disappeared")
            if cur["status"] == "completed":
                return cur["result"] or ""
            if cur["status"] in ("failed", "cancelled"):
                raise RuntimeError(f"agent task {cur['status']}: {cur['error'] or ''}")
            await asyncio.sleep(2)
        return f"task {task['id']} still running after an hour (see Agents)"
    if t == "workflow":
        from app.workflows.engine import engine
        rid = engine.start_run(step.get("workflow_id") or "", "automation",
                               {"event": ctx.get("event"), "result": ctx.get("result")},
                               f"automation:{a['id']}")
        return f"workflow run {rid}"
    raise RuntimeError(f"unknown step {t}")


async def execute(a, event, trigger, by="automation"):
    """Runs the Do steps of one automation for one event; returns the run."""
    run = {"id": uuid.uuid4().hex[:12], "automation_id": a["id"], "name": a["name"],
           "trigger": trigger, "event": _short(event), "started_at": iso(), "status": "running",
           "steps": [], "by": by}
    record(run)
    ctx = {"event": event, "result": "", "automation": {"name": a["name"]}, "now": iso()}
    try:
        for i, step in enumerate(a.get("do") or []):
            st = {"type": step.get("type"), "status": "running"}
            run["steps"].append(st)
            try:
                out = await do_step(a, step, ctx, run["id"])
            except Exception as exc:  # noqa: BLE001
                st.update(status="failed", error=str(exc)[:600])
                raise
            st.update(status="done", output=str(out)[:3000])
            if step.get("type") in ("ask_ai", "agent"):
                ctx["result"] = out
                ctx[f"step{i + 1}"] = out
        run["status"] = "done"
    except asyncio.CancelledError:
        run["status"] = "cancelled"
        raise
    except Exception as exc:  # noqa: BLE001
        run["status"], run["error"] = "failed", str(exc)[:600]
        from app.workflows.notify import notify
        notify(f"Automation failed: {a['name']}", run["error"], "error", "automation", "automations")
    finally:
        run["finished_at"] = iso()
        record(run)
        patch_state(a["id"], last_done=iso(), last_status=run["status"])
    return run


def _short(event):
    out = {}
    for k, v in (event or {}).items():
        if k == "text":
            continue
        out[k] = v[:500] if isinstance(v, str) else v
    return out


def fire(a, event, trigger, by="automation", check=True):
    """Checks Only if and starts the run in the background. Returns the ledger entry."""
    reason = check_conditions(a, event) if check else None
    if reason is None and a["id"] in _running:
        reason = "the previous run is still going"
    if reason:
        run = {"id": uuid.uuid4().hex[:12], "automation_id": a["id"], "name": a["name"],
               "trigger": trigger, "event": _short(event), "started_at": iso(), "finished_at": iso(),
               "status": "skipped", "reason": reason, "steps": [], "by": by}
        record(run)
        return run
    patch_state(a["id"], last_fired=iso())
    task = asyncio.get_running_loop().create_task(execute(a, event, trigger, by))
    _running[a["id"]] = task
    task.add_done_callback(lambda _t, aid=a["id"]: _running.pop(aid, None))
    return {"status": "started", "automation_id": a["id"]}


# ---- When: watchers ---------------------------------------------------------------

def next_schedule(when, after=None):
    from app.workflows import cron
    return cron.next_time(when.get("cron") or "0 8 * * *", after or now(),
                          when.get("timezone") or "local").astimezone(timezone.utc)


def check_schedule(a, at):
    when, st = a["when"], a.get("state") or {}
    nxt = st.get("next_run")
    if not nxt:
        patch_state(a["id"], next_run=iso(next_schedule(when, at)))
        return []
    due = datetime.fromisoformat(nxt)
    if at < due:
        return []
    patch_state(a["id"], next_run=iso(next_schedule(when, at)))
    if (at - due).total_seconds() > LATE:
        if when.get("catch_up", True):
            return [{"title": "Missed run (the Mac was asleep or the app was off)", "missed": True,
                     "scheduled_for": nxt}]
        record({"id": uuid.uuid4().hex[:12], "automation_id": a["id"], "name": a["name"],
                "trigger": "schedule", "event": {"scheduled_for": nxt}, "started_at": iso(),
                "finished_at": iso(), "status": "missed", "steps": [],
                "reason": "the Mac was asleep or the app was off; catch-up is off"})
        return []
    return [{"title": "Scheduled run", "scheduled_for": nxt}]


def folder_path(raw):
    p = Path(os.path.expanduser(raw or ""))
    if not raw or not p.is_absolute():
        raise ValueError("Choose a full folder path, e.g. ~/Downloads")
    p = p.resolve()
    from app.agents.tools import forbidden_roots
    for root in forbidden_roots():
        r = root.resolve() if root.exists() else root
        if p == r or p.is_relative_to(r):
            raise ValueError(f"This folder is protected ({root})")
    if p == Path("/") or p == Path.home().resolve():
        raise ValueError("Pick a folder, not the whole disk or home folder")
    return p


def scan_folder(when):
    root = folder_path(when.get("path"))
    if not root.is_dir():
        return None
    pattern = (when.get("pattern") or "*").strip() or "*"
    pats = [x.strip() for x in pattern.split(",") if x.strip()]
    files = {}
    walker = root.rglob("*") if when.get("recursive") else root.glob("*")
    for f in walker:
        if len(files) >= FOLDER_MAX_FILES:
            break
        name = f.name
        if name.startswith(".") or name.endswith((".download", ".crdownload", ".part", ".tmp")):
            continue
        if not any(fnmatch.fnmatch(name.lower(), p.lower()) for p in pats):
            continue
        try:
            s = f.stat()
        except OSError:
            continue
        if f.is_file():
            files[str(f)] = (s.st_size, s.st_mtime)
    return files


def read_text(path, limit=20_000):
    p = Path(path)
    if p.suffix.lower() not in TEXT_EXT:
        return ""
    try:
        return p.read_text(errors="replace")[:limit]
    except OSError:
        return ""


def check_folder(a):
    """Polls the folder. A new or changed file fires only once it stopped
    changing between two checks (a download or copy has finished)."""
    when = a["when"]
    try:
        files = scan_folder(when)
    except ValueError:
        return []
    if files is None:
        return []
    w = _watch.setdefault(a["id"], {})
    if w.get("key") != (when.get("path"), when.get("pattern"), when.get("recursive")):
        w.clear()
        w.update(key=(when.get("path"), when.get("pattern"), when.get("recursive")),
                 known=files, pending={})
        return []
    known, pending = w["known"], w["pending"]
    events = []
    want = when.get("on") or "created"
    for path, sig in files.items():
        if path in pending:
            psig, kind = pending[path]
            if psig != sig:                      # still being written
                pending[path] = (sig, kind)
                continue
            pending.pop(path)
            known[path] = sig
            if want in ("any", kind):
                events.append({"title": f"File {kind}: {Path(path).name}", "path": path,
                               "name": Path(path).name, "change": kind, "size": sig[0],
                               "text": read_text(path)})
        elif known.get(path) != sig:
            pending[path] = (sig, "created" if path not in known else "modified")
    for path in list(pending):
        if path not in files:
            pending.pop(path)
    for path in list(known):
        if path not in files:
            known.pop(path)
            if want in ("deleted", "any"):
                events.append({"title": f"File deleted: {Path(path).name}", "path": path,
                               "name": Path(path).name, "change": "deleted"})
    return events[:10]


def parse_feed(xml_text):
    head = xml_text[:20000].upper()
    if "<!ENTITY" in head:
        raise ValueError("feeds with entities are refused")
    if "<!DOCTYPE" in head:
        xml_text = re.sub(r"(?is)<!DOCTYPE[^>\[]*>", "", xml_text, count=1)
    root = ET.fromstring(xml_text)
    items = []
    for el in root.iter():
        tag = el.tag.rsplit("}", 1)[-1]
        if tag not in ("item", "entry"):
            continue
        def child(name):
            for c in el:
                if c.tag.rsplit("}", 1)[-1] == name:
                    return c
            return None
        def text_of(*names):
            for n in names:
                c = child(n)
                if c is not None:
                    return c.text or ""
            return ""
        title = text_of("title")
        link_el = child("link")
        link = ""
        if link_el is not None:
            link = link_el.get("href") or (link_el.text or "")
        guid = text_of("guid", "id") or link or title
        summary = re.sub(r"<[^>]+>", " ", text_of("description", "summary", "content"))
        summary = re.sub(r"\s+", " ", summary).strip()
        items.append({"title": title.strip(), "link": link.strip(), "id": guid.strip(),
                      "summary": summary[:2000]})
    return items


async def check_rss(a, at):
    when, st = a["when"], a.get("state") or {}
    every = max(5, int(when.get("minutes") or 30))
    last = st.get("rss_checked")
    if last and at - datetime.fromisoformat(last) < timedelta(minutes=every):
        return []
    patch_state(a["id"], rss_checked=iso(at))
    url = (when.get("url") or "").strip()
    if not url.startswith(("http://", "https://")):
        return []
    try:
        async with httpx.AsyncClient(timeout=20, follow_redirects=True, max_redirects=3) as c:
            r = await c.get(url, headers={"User-Agent": "MacLocalAIOS-Automations/1.0"})
        r.raise_for_status()
        items = parse_feed(r.text[:3_000_000])
    except Exception as exc:  # noqa: BLE001
        patch_state(a["id"], rss_error=str(exc)[:200])
        return []
    seen = list(st.get("rss_seen") or [])
    fresh = [i for i in items if i["id"] and i["id"] not in seen]
    patch_state(a["id"], rss_seen=([i["id"] for i in items] + seen)[:300], rss_error=None)
    if not st.get("rss_seen") and not st.get("rss_seeded"):
        patch_state(a["id"], rss_seeded=True)   # first look: remember what is there, fire nothing
        return []
    return [{"title": i["title"], "link": i["link"], "summary": i["summary"], "feed": url}
            for i in fresh[:5]]


def check_failed(a, at):
    when = a["when"]
    source = when.get("source") or "any"
    out = []
    last = (a.get("state") or {}).get("failed_checked")
    patch_state(a["id"], failed_checked=iso(at))
    if source in ("any", "agents") and last:
        try:
            from app.agents import store as astore
            for t in astore.q("SELECT id, agent_id, title, error, finished_at, tag FROM tasks "
                              "WHERE status='failed' AND finished_at > ? ORDER BY finished_at LIMIT 10",
                              (last,)):
                if str(t.get("tag") or "").startswith("automation:"):
                    continue
                out.append({"title": f"Agent task failed: {t['title']}", "source": "agents",
                            "agent": t["agent_id"], "error": (t.get("error") or "")[:2000]})
        except Exception:  # noqa: BLE001
            pass
    for ev in list(_pending_failures):
        if source in ("any", ev.get("source")):
            out.append(ev)
    return out[:10]


def running_apps():
    try:
        import psutil
    except ImportError:
        return set()
    names = set()
    for p in psutil.process_iter(["name", "exe"]):
        try:
            exe = p.info.get("exe") or ""
            m = re.search(r"/([^/]+)\.app/Contents/MacOS/", exe)
            names.add((m.group(1) if m else p.info.get("name") or "").lower())
        except Exception:  # noqa: BLE001
            continue
    names.discard("")
    return names


def check_app(a, apps):
    want = (a["when"].get("app") or "").strip().lower().removesuffix(".app")
    if not want:
        return []
    w = _watch.setdefault(a["id"], {})
    was = w.get("app_running")
    now_running = want in apps
    w["app_running"] = now_running
    if was is False and now_running:
        return [{"title": f"{a['when'].get('app')} opened", "app": a["when"].get("app")}]
    return []


async def tick(at=None):
    at = at or now()
    autos = [a for a in load()["automations"] if a.get("enabled")]
    apps = running_apps() if any(a["when"].get("type") == "app" for a in autos) else set()
    fired = []
    for a in autos:
        t = a["when"].get("type")
        try:
            if t == "schedule":
                events = check_schedule(a, at)
            elif t == "folder":
                events = await asyncio.to_thread(check_folder, a)
            elif t == "rss":
                events = await check_rss(a, at)
            elif t == "failed":
                events = check_failed(a, at)
            elif t == "app":
                events = check_app(a, apps)
            else:
                events = []
        except Exception:  # noqa: BLE001
            log.exception("automation check failed: %s", a.get("id"))
            continue
        a = get(a["id"]) or a
        for ev in events:
            fired.append(fire(a, ev, t))
            a = get(a["id"]) or a
    _pending_failures.clear()
    return fired


async def loop():
    while True:
        try:
            await tick()
        except Exception:  # noqa: BLE001
            log.exception("automations tick failed")
        await asyncio.sleep(TICK)


def on_notification(title, body, level, source):
    """Called by notify(): errors become 'Something failed' events."""
    if level not in ("error", "critical") or source == "automation":
        return
    src = {"workflow": "workflows", "monitoring": "services"}.get(source or "", source or "other")
    if len(_pending_failures) < 50:
        _pending_failures.append({"title": title, "error": (body or "")[:2000], "source": src})


# ---- validation ------------------------------------------------------------------

def validate(a):
    when = a.get("when") or {}
    t = when.get("type")
    if t not in WHEN:
        raise ValueError("Choose what starts the automation")
    if t == "schedule":
        from app.workflows import cron
        try:
            cron.next_time(when.get("cron") or "", now(), when.get("timezone") or "local")
        except Exception as exc:  # noqa: BLE001
            raise ValueError(f"Schedule: {exc}") from exc
    if t == "folder":
        folder_path(when.get("path"))
    if t == "rss" and not str(when.get("url") or "").startswith(("http://", "https://")):
        raise ValueError("Feed address must start with http:// or https://")
    if t == "app" and not str(when.get("app") or "").strip():
        raise ValueError("Type the app name, e.g. Xcode")
    for c in a.get("only_if") or []:
        if c.get("type") not in ONLY_IF:
            raise ValueError("Unknown condition")
        if c["type"] == "time":
            for k in ("from", "to"):
                if c.get(k) and not re.fullmatch(r"([01]\d|2[0-3]):[0-5]\d", c[k]):
                    raise ValueError("Times look like 08:00")
    steps = a.get("do") or []
    if not steps:
        raise ValueError("Add at least one step under Do")
    for s in steps:
        if s.get("type") not in DO:
            raise ValueError("Unknown step")
        if s["type"] in ("ask_ai", "agent") and not str(s.get("prompt") or "").strip():
            raise ValueError("Write what the AI should do")
        if s["type"] == "agent" and not s.get("agent_id"):
            raise ValueError("Choose an agent")
        if s["type"] == "workflow" and not s.get("workflow_id"):
            raise ValueError("Choose a workflow")


def view(a, request_base=""):
    out = {k: v for k, v in a.items() if k != "token"}
    st = a.get("state") or {}
    out["state"] = {k: st.get(k) for k in ("next_run", "last_fired", "last_done", "last_status",
                                            "rss_error") if st.get(k)}
    if a["when"].get("type") == "webhook":
        out["webhook_path"] = f"{HOOK_PREFIX}{a['id']}/{a.get('token', '')}"
    out["running"] = a["id"] in _running
    return out


# ---- templates (starting points) --------------------------------------------------

TEMPLATES = [
    {"id": "morning", "name": "Morning briefing",
     "when": {"type": "schedule", "cron": "0 8 * * 1-5", "timezone": "local", "catch_up": True},
     "only_if": [],
     "do": [{"type": "ask_ai", "prompt": "Write me a short plan for today ({{now}}): three focus "
             "points and one tip to stay productive."},
            {"type": "notify", "title": "Good morning", "body": "{{result}}"}]},
    {"id": "downloads", "name": "Summarize new files in Downloads",
     "when": {"type": "folder", "path": "~/Downloads", "pattern": "*.txt, *.md, *.csv, *.log",
              "on": "created"},
     "only_if": [],
     "do": [{"type": "ask_ai", "prompt": "Summarize this file in 3 bullets.\n\nFile: {{event.name}}\n\n"
             "{{event.text}}"},
            {"type": "notify", "title": "New file: {{event.name}}", "body": "{{result}}"}]},
    {"id": "rss", "name": "New article in a feed",
     "when": {"type": "rss", "url": "https://www.cisa.gov/cybersecurity-advisories/all.xml", "minutes": 60},
     "only_if": [{"type": "contains", "text": "cisco, juniper, palo alto, fortinet"}],
     "do": [{"type": "ask_ai", "prompt": "Explain in 2 sentences why this matters for a network "
             "admin:\n\n{{event.title}}\n{{event.summary}}\n{{event.link}}"},
            {"type": "notify", "title": "{{event.title}}", "body": "{{result}}\n{{event.link}}"}]},
    {"id": "failed", "name": "Explain failures",
     "when": {"type": "failed", "source": "any"},
     "only_if": [{"type": "cooldown", "minutes": 10}],
     "do": [{"type": "ask_ai", "prompt": "Something failed in my Mac Local AI OS. Explain the likely "
             "cause and the first thing to check, in 3 short lines.\n\n{{event.title}}\n{{event.error}}"},
            {"type": "notify", "title": "Why it failed: {{event.title}}", "body": "{{result}}",
             "level": "warning"}]},
    {"id": "webhook", "name": "Webhook to the Supervisor",
     "when": {"type": "webhook"},
     "only_if": [],
     "do": [{"type": "agent", "agent_id": "supervisor", "wait": True,
             "prompt": "A webhook arrived. Look at it and tell me if I need to act:\n\n{{event.body}}"},
            {"type": "notify", "title": "Webhook handled", "body": "{{result}}"}]},
]


# ---- API ---------------------------------------------------------------------------

router = APIRouter(prefix="/api/v1/automations", tags=["automations"])
auth = [Depends(authorize)]


def who(request):
    return (getattr(request.state, "principal", None) or {}).get("user", "local")


class AutomationBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str = Field(min_length=1, max_length=80)
    enabled: bool = True
    when: dict
    only_if: list[dict] = Field(default_factory=list, max_length=10)
    do: list[dict] = Field(min_length=1, max_length=10)


def _clean(body):
    a = body.model_dump()
    if len(json.dumps(a)) > 40_000:
        raise HTTPException(422, "Automation is too large")
    try:
        validate(a)
    except ValueError as exc:
        raise HTTPException(422, str(exc))
    return a


@router.get("", dependencies=auth)
async def list_all():
    return {"automations": [view(a) for a in load()["automations"]], "runs": runs(limit=60),
            "catalog": {"when": WHEN, "only_if": ONLY_IF, "do": DO},
            "templates": TEMPLATES}


@router.post("", status_code=201, dependencies=auth)
async def create(body: AutomationBody, request: Request):
    a = _clean(body)
    if len(load()["automations"]) >= MAX_AUTOMATIONS:
        raise HTTPException(409, "Too many automations")
    a.update(id=uuid.uuid4().hex[:10], created_at=iso(), updated_at=iso(), state={},
             token=secrets.token_urlsafe(24))
    put(a)
    audit_log.record("automation.create", {"automation": a["id"], "by": who(request)})
    return view(a)


def _or_404(aid):
    a = get(aid)
    if a is None:
        raise HTTPException(404, "Automation not found")
    return a


@router.put("/{aid}", dependencies=auth)
async def update(aid: str, body: AutomationBody, request: Request):
    old = _or_404(aid)
    a = _clean(body)
    state = old.get("state") or {}
    if a["when"] != old["when"]:
        state = {k: v for k, v in state.items() if k in ("last_fired", "last_done", "last_status")}
        _watch.pop(aid, None)
    a.update(id=aid, created_at=old["created_at"], updated_at=iso(), state=state,
             token=old.get("token") or secrets.token_urlsafe(24))
    put(a)
    audit_log.record("automation.update", {"automation": aid, "by": who(request)})
    return view(a)


@router.delete("/{aid}", status_code=204, dependencies=auth)
async def delete(aid: str, request: Request):
    _or_404(aid)
    t = _running.pop(aid, None)
    if t:
        t.cancel()
    with _lock:
        d = load()
        d["automations"] = [x for x in d["automations"] if x["id"] != aid]
        save(d)
    _watch.pop(aid, None)
    audit_log.record("automation.delete", {"automation": aid, "by": who(request)})


class RunBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    event: dict = Field(default_factory=dict)
    skip_conditions: bool = True


@router.post("/{aid}/run", dependencies=auth)
async def run_now(aid: str, body: RunBody, request: Request):
    a = _or_404(aid)
    if aid in _running:
        raise HTTPException(409, "It is already running")
    event = {"title": "Run by hand", **body.event}
    return fire(a, event, "manual", who(request), check=not body.skip_conditions)


@router.post("/{aid}/token", dependencies=auth)
async def rotate(aid: str):
    a = _or_404(aid)
    a["token"] = secrets.token_urlsafe(24)
    put(a)
    return view(a)


@router.get("/{aid}/runs", dependencies=auth)
async def list_runs(aid: str):
    _or_404(aid)
    return {"runs": runs(aid, 100)}


@router.post("/hook/{aid}/{token}", status_code=202)
async def webhook(aid: str, token: str, request: Request):
    """Public on this Mac (and over the LAN/DashX when those are on): the
    secret in the address is the key. 30 calls a minute at most."""
    a = get(aid)
    if (a is None or a["when"].get("type") != "webhook" or not a.get("enabled")
            or not hmac.compare_digest(token.encode(), str(a.get("token") or "").encode())):
        raise HTTPException(404, "Not found")
    hits = [t for t in _hook_hits.get(aid, []) if time.monotonic() - t < 60]
    if len(hits) >= 30:
        raise HTTPException(429, "Too many calls")
    _hook_hits[aid] = hits + [time.monotonic()]
    raw = (await request.body())[:200_000]
    text = raw.decode("utf-8", errors="replace")
    try:
        data = json.loads(text) if text.strip() else {}
    except ValueError:
        data = None
    event = {"title": f"Webhook: {a['name']}", "body": text[:20_000],
             "data": data if isinstance(data, dict) else {}}
    r = fire(a, event, "webhook", "webhook")
    return {"status": r["status"], **({"reason": r["reason"]} if r.get("reason") else {})}
