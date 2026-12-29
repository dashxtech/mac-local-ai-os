"""172: drafts written by agents (emails, posts, DMs).

A draft tool always waits for the user's OK in Approvals, where the text can
be edited. Approving only saves the draft here: nothing is ever sent by
the app. The user copies it or opens it in Mail from the Tools page.
Stored in data/drafts.json (newest first, last 300 kept).
"""
import json
import os
import threading
import uuid
from datetime import datetime, timezone

from app.core.config import DATA_DIR

DRAFTS_FILE = DATA_DIR / "drafts.json"
KEEP = 300
_lock = threading.Lock()
PLATFORMS = ("x", "linkedin", "facebook", "instagram", "threads", "bluesky",
             "mastodon", "slack", "teams", "sms", "other")


def now():
    return datetime.now(timezone.utc).isoformat()


def load():
    try:
        data = json.loads(DRAFTS_FILE.read_text())
        return data if isinstance(data, list) else []
    except (OSError, ValueError):
        return []


def _save(items):
    DRAFTS_FILE.parent.mkdir(parents=True, exist_ok=True)
    tmp = DRAFTS_FILE.with_suffix(".tmp")
    tmp.write_text(json.dumps(items[:KEEP], indent=1))
    os.chmod(tmp, 0o600)
    os.replace(tmp, DRAFTS_FILE)


def add(kind, fields, agent_id, task_id):
    item = {"id": uuid.uuid4().hex[:12], "kind": kind, "created_at": now(),
            "agent_id": agent_id, "task_id": task_id, "status": "ready", **fields}
    with _lock:
        _save([item] + load())
    return item


def update(draft_id, status):
    with _lock:
        items = load()
        for d in items:
            if d["id"] == draft_id:
                d["status"] = status
                d["updated_at"] = now()
                _save(items)
                return d
    return None


def delete(draft_id):
    with _lock:
        items = load()
        rest = [d for d in items if d["id"] != draft_id]
        if len(rest) == len(items):
            return False
        _save(rest)
        return True


def check_email(args):
    to = str(args.get("to") or "").strip()
    subject = str(args.get("subject") or "").strip()
    body = str(args.get("body") or "")
    if len(to) > 500 or len(subject) > 300 or len(body) > 50_000:
        raise ValueError("Draft is too long")
    if not body.strip():
        raise ValueError("Missing argument: body")
    return {"to": to, "subject": subject, "body": body}


def check_post(args):
    platform = str(args.get("platform") or "other").strip().lower()
    if platform in ("twitter", "x.com"):
        platform = "x"
    if platform not in PLATFORMS:
        platform = "other"
    text = str(args.get("text") or "")
    if not text.strip():
        raise ValueError("Missing argument: text")
    if len(text) > 20_000:
        raise ValueError("Draft is too long")
    return {"platform": platform, "text": text}
