"""164I: central security audit log (data/audit.jsonl, append only).

Records who/what changed security relevant state: sessions, vault,
connections, policies, data sent to cloud providers. Never stores
secrets or message content.
"""
import json
import os
from datetime import datetime, timezone

from fastapi import APIRouter, Depends, Query

from app.core.config import DATA_DIR

AUDIT_FILE = DATA_DIR / "audit.jsonl"


def record(event, details=None):
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    line = json.dumps({
        "time": datetime.now(timezone.utc).isoformat(),
        "event": event,
        **({"details": details} if details else {}),
    })
    fd = os.open(AUDIT_FILE, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
    with os.fdopen(fd, "a") as f:
        f.write(line + "\n")


def read(limit=200, event=None):
    try:
        lines = AUDIT_FILE.read_text().splitlines()
    except OSError:
        return []
    out = []
    for line in reversed(lines):
        try:
            item = json.loads(line)
        except ValueError:
            continue
        if event and not item.get("event", "").startswith(event):
            continue
        out.append(item)
        if len(out) >= limit:
            break
    return out


def make_router():
    from app.services.model_operations import authorize
    router = APIRouter(prefix="/api/v1/security/audit", tags=["audit"],
                       dependencies=[Depends(authorize)])

    @router.get("")
    async def audit_events(limit: int = Query(default=200, ge=1, le=2000),
                           event: str | None = Query(default=None, max_length=64)):
        return {"events": read(limit, event)}

    return router
