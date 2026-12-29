"""Backup models for Hub quick answers and Ask AI chats.

When the chat engine (Claude Code, Codex, a cloud API...) hits its plan limit or
has a subscription / sign-in problem, the answer is given by the next model in
this list instead. The same error sorting and "skip for a while" memory as the
agents' backup engines (app.agents.llm) is used, so a used-up subscription is
skipped by agents and chats alike.

Order of backups: the list in Settings (data/chat-backups.json); when it is
empty, the other engines Auto routing found suitable (Auto only); last, the
local model."""
import json
from pathlib import Path

MAX_BACKUPS = 4


def _file():
    from app.core.config import DATA_DIR
    return Path(DATA_DIR) / "chat-backups.json"


def load():
    try:
        data = json.loads(_file().read_text())
    except (OSError, ValueError):
        data = {}
    items = []
    for item in data.get("backups") or []:
        if isinstance(item, dict) and isinstance(item.get("provider"), str) and item["provider"]:
            opt = {"provider": item["provider"], "model": item.get("model") or None}
            if opt not in items:
                items.append(opt)
    return {"enabled": data.get("enabled", True) is not False, "backups": items[:MAX_BACKUPS]}


def save(new):
    cur = load()
    if "enabled" in new:
        cur["enabled"] = bool(new["enabled"])
    if "backups" in new:
        cur["backups"] = []
        for item in new["backups"] or []:
            opt = {"provider": item["provider"], "model": item.get("model") or None}
            if opt not in cur["backups"]:
                cur["backups"].append(opt)
        cur["backups"] = cur["backups"][:MAX_BACKUPS]
    path = _file()
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(cur, indent=1))
    tmp.replace(path)
    return cur


def chain(primary, primary_model=None, route_explain=None, available=None):
    """Backups to try after `primary`, in order, without engines that are
    switched off, not ready or skipped right now (plan limit used up)."""
    from app.agents import llm
    s = load()
    if not s["enabled"]:
        return []
    out = []

    def add(opt):
        if opt["provider"] == primary and (opt["model"] or None) == (primary_model or None):
            return
        if available is not None and not available.get(opt["provider"], False):
            return
        if llm.is_out(opt["provider"]):
            return
        if opt not in out:
            out.append(opt)

    for opt in s["backups"]:
        add(opt)
    if not s["backups"]:
        for c in (route_explain or {}).get("candidates") or []:
            if c.get("eligible") and c.get("id") != primary:
                add({"provider": c["id"], "model": None})
        try:
            if not llm._is_local(primary):
                add({"provider": llm.local_default(), "model": None})
        except Exception:  # noqa: BLE001
            pass
    return out[:MAX_BACKUPS]


def problem(provider_id, reason):
    """'limit' / 'subscription' when a chat engine failed because of its plan,
    else None. Local engines never count (they have no plan)."""
    from app.agents import llm
    try:
        if llm._is_local(provider_id):
            return None
    except Exception:  # noqa: BLE001
        return None
    return llm.problem_kind(reason)
