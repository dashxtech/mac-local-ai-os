"""Inbox "Approve rest of this task": after you approve one step, the same
tool may run again in the same task without asking (until the task ends).

Never for sending, posting or drafts (each one is shown to you), and never
after text that gives orders to or addresses an AI was seen in the task.
"""
import json
import os
import threading
from datetime import datetime, timezone

from app.core.config import DATA_DIR

FILE = DATA_DIR / "task-allow.json"
BY = "You (rest of this task)"
NEVER = {"app_send", "draft_email", "draft_post"}
KEEP = 200
_lock = threading.Lock()


def _load():
    try:
        d = json.loads(FILE.read_text())
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


def allow(task_id, tool):
    if tool in NEVER:
        raise ValueError("Sending, posting and drafts are always shown to you one by one")
    with _lock:
        d = _load()
        entry = d.pop(task_id, {"tools": []})
        if tool not in entry["tools"]:
            entry["tools"].append(tool)
        entry["at"] = datetime.now(timezone.utc).isoformat()
        d[task_id] = entry
        while len(d) > KEEP:
            d.pop(next(iter(d)))
        FILE.parent.mkdir(parents=True, exist_ok=True)
        tmp = FILE.with_suffix(".tmp")
        tmp.write_text(json.dumps(d, indent=1))
        os.replace(tmp, FILE)


def allowed(task_id, tool):
    return tool not in NEVER and tool in (_load().get(task_id) or {}).get("tools", [])
