"""Module 29: data retention and resource limits.

data/system-settings.json:
  {"retention": {"conversations_days": 0, "agent_runs_days": 0, "workflow_runs_days": 0,
                 "notifications_days": 90},
   "limits": {"agent_workers": 2}}
0 days = keep forever. Clean-up runs every 6 hours and on demand; it only removes
finished items (never a running chat, task or workflow). The audit log is never
trimmed, telemetry history has its own retention on the Hardware page.
"""
import json
import os
import sqlite3
from datetime import datetime, timedelta, timezone

from app.core.config import DATA_DIR

SETTINGS_FILE = DATA_DIR / "system-settings.json"

RETENTION = {
    "conversations_days": "Ask AI and Hub conversations (by last activity)",
    "agent_runs_days": "Finished agent tasks, their steps and approvals",
    "workflow_runs_days": "Finished workflow runs",
    "notifications_days": "Notifications",
}
DEFAULTS = {"retention": {"conversations_days": 0, "agent_runs_days": 0, "workflow_runs_days": 0,
                          "notifications_days": 90},
            "limits": {"agent_workers": 2}}
MAX_DAYS = 3650


def settings():
    try:
        raw = json.loads(SETTINGS_FILE.read_text())
    except (OSError, ValueError):
        raw = {}
    out = {"retention": dict(DEFAULTS["retention"]), "limits": dict(DEFAULTS["limits"])}
    for key in RETENTION:
        v = (raw.get("retention") or {}).get(key)
        if isinstance(v, int) and 0 <= v <= MAX_DAYS:
            out["retention"][key] = v
    w = (raw.get("limits") or {}).get("agent_workers")
    if isinstance(w, int) and 1 <= w <= 8:
        out["limits"]["agent_workers"] = w
    return out


def save(new):
    SETTINGS_FILE.parent.mkdir(parents=True, exist_ok=True)
    tmp = SETTINGS_FILE.with_suffix(".tmp")
    tmp.write_text(json.dumps(new, indent=1))
    os.chmod(tmp, 0o600)
    os.replace(tmp, SETTINGS_FILE)
    apply_limits(new)
    return settings()


def apply_limits(s=None):
    """Live: the agent runtime picks up the new worker count at once."""
    s = s or settings()
    from app.agents.runtime import runtime
    runtime.workers = s["limits"]["agent_workers"]
    runtime.notify()


def _cutoff(days, now=None):
    now = now or datetime.now(timezone.utc)
    return (now - timedelta(days=days)).strftime("%Y-%m-%dT%H:%M:%S")


def _conversations(days, dry, now=None):
    from app.services.conversation_store import DB_PATH
    if not DB_PATH.exists():
        return 0
    cut = _cutoff(days, now)
    c = sqlite3.connect(DB_PATH, timeout=10)
    try:
        c.execute("PRAGMA foreign_keys = ON")
        where = ("updated_at < ? AND NOT EXISTS (SELECT 1 FROM messages m WHERE m.conversation_id = conversations.id "
                 "AND m.status = 'streaming')")
        n = c.execute(f"SELECT COUNT(*) FROM conversations WHERE {where}", (cut,)).fetchone()[0]
        if n and not dry:
            c.execute(f"DELETE FROM conversations WHERE {where}", (cut,))
            c.commit()
        return n
    finally:
        c.close()


def _agent_runs(days, dry, now=None):
    from app.agents import store
    cut = _cutoff(days, now)
    rows = store.q("SELECT id FROM tasks WHERE status IN ('completed','failed','cancelled') "
                   "AND COALESCE(finished_at, updated_at) < ?", (cut,))
    ids = [r["id"] for r in rows]
    if ids and not dry:
        for i in range(0, len(ids), 500):
            part = ids[i:i + 500]
            marks = ",".join("?" * len(part))
            store.ex(f"DELETE FROM steps WHERE task_id IN ({marks})", part)
            store.ex(f"DELETE FROM approvals WHERE task_id IN ({marks}) AND status != 'pending'", part)
            store.ex(f"DELETE FROM tasks WHERE id IN ({marks})", part)
    return len(ids)


def _workflow_runs(days, dry, now=None):
    from app.workflows import store
    cut = _cutoff(days, now)
    rows = store.q("SELECT id FROM runs WHERE status IN ('completed','failed','cancelled') "
                   "AND COALESCE(finished_at, updated_at) < ?", (cut,))
    ids = [r["id"] for r in rows]
    if ids and not dry:
        for i in range(0, len(ids), 500):
            part = ids[i:i + 500]
            marks = ",".join("?" * len(part))
            store.ex(f"DELETE FROM node_runs WHERE run_id IN ({marks})", part)
            store.ex(f"DELETE FROM runs WHERE id IN ({marks})", part)
    return len(ids)


def _notifications(days, dry, now=None):
    from app.workflows import store
    cut = _cutoff(days, now)
    n = store.q1("SELECT COUNT(*) AS n FROM notifications WHERE created_at < ?", (cut,))["n"]
    if n and not dry:
        store.ex("DELETE FROM notifications WHERE created_at < ?", (cut,))
    return n


CLEANERS = {"conversations_days": _conversations, "agent_runs_days": _agent_runs,
            "workflow_runs_days": _workflow_runs, "notifications_days": _notifications}


def run(dry=False, now=None, s=None):
    """Returns {key: number removed (or that would be removed)}; 0-day rules are skipped."""
    s = s or settings()
    out = {}
    for key, fn in CLEANERS.items():
        days = s["retention"][key]
        if not days:
            out[key] = 0
            continue
        try:
            out[key] = fn(days, dry, now)
        except (sqlite3.Error, OSError):
            out[key] = 0
    if not dry and any(out.values()):
        from app.services import audit_log
        audit_log.record("retention.cleanup", out)
    return out
