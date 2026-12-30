"""Engines that were removed from the app, and what replaces them.

Gemini CLI was removed: Google moved personal accounts to Antigravity CLI. Saved
chat settings that still name it move to Antigravity when that is installed, else
back to Auto. An agent keeps the old name as "no engine chosen": its runs say so, use
its backup engine, and the Agents page asks for a new one.

Antigravity answers in chats only (see chat_only in cli.py), so agents that used it
move to their first backup engine or to the local model.
"""
import json
import logging
import os
import re

log = logging.getLogger("local_ai.retired")

OLD = "gemini_cli"
NEW = "antigravity"
NAMES = {OLD: "Gemini CLI"}
NOTE = ("Gemini CLI was removed from Mac Local AI OS, so no engine is chosen here. "
        "Pick another engine.")

# settings file -> what an old engine becomes without Antigravity:
# "auto", DROP (remove the list entry) or KEEP (the run explains it)
KEEP, DROP = object(), object()
FILES = {
    "telegram.json": "auto", "discord.json": "auto", "whatsapp.json": "auto", "imessage.json": "auto",
    "router-settings.json": "auto", "presets.json": "auto", "compat-api.json": "auto",
    "chat-backups.json": DROP, "automations.json": KEEP, "budgets.json": KEEP, "subscriptions.json": KEEP,
}
KEYS = ("provider", "engine", "default_engine")


def replacement():
    """Antigravity when it is installed, else None. A block you set on Gemini CLI
    is not worked around: then nothing is moved."""
    from app.providers.cli import CLI_PROVIDERS
    from app.services import policies
    if OLD in policies.load().blocked_providers:
        return None
    return NEW if CLI_PROVIDERS[NEW].path() else None


def _swap(obj, new, unset):
    """A copy of a settings value with the old engine replaced."""
    if isinstance(obj, list):
        out = []
        for item in obj:
            old_entry = isinstance(item, dict) and item.get("provider") == OLD
            if old_entry and not new and unset is DROP:
                continue
            item = _swap(item, new, unset)
            if old_entry and unset is DROP and item in out:
                continue   # Antigravity was already a backup
            out.append(item)
        return out
    if not isinstance(obj, dict):
        return obj
    value = new or unset
    out = {}
    for k, v in obj.items():
        engine_key = k in KEYS or (k == "target" and obj.get("scope") == "provider")
        out[k] = value if engine_key and v == OLD and isinstance(value, str) else _swap(v, new, unset)
    if isinstance(obj.get("preferences"), dict) and isinstance(value, str):   # Model Router rules
        out["preferences"] = {k: value if v == OLD else v for k, v in obj["preferences"].items()}
    if obj.get("provider") == OLD and out["provider"] != OLD and "model" in out:
        out["model"] = None
    return out


def _migrate_files(new):
    from app.core.config import DATA_DIR
    changed = []
    for name, unset in FILES.items():
        path = DATA_DIR / name
        try:
            text = path.read_text()
            if f'"{OLD}"' not in text:
                continue
            data = json.loads(text)
            # automations are not chats, so they do not move to Antigravity
            fixed = _swap(data, None if name == "automations.json" else new, unset)
            if fixed == data:
                continue
            tmp = path.with_suffix(".tmp")
            tmp.write_text(json.dumps(fixed, indent=1, ensure_ascii=False))
            os.chmod(tmp, path.stat().st_mode & 0o777)
            os.replace(tmp, path)
            changed.append(name)
        except FileNotFoundError:
            continue
        except (OSError, ValueError) as exc:
            log.warning("could not update %s: %s", name, exc)
    return changed


def _migrate_agents():
    """-> names left without an engine"""
    from app.agents import store
    unset = []
    for a in store.list_agents():
        if a.get("provider") == OLD:
            unset.append(a["name"])
        backups = a.get("fallbacks") or []
        if any(isinstance(f, dict) and f.get("provider") == OLD for f in backups):
            store.save_agent({"id": a["id"], "fallbacks": _swap(backups, None, DROP)})
    return unset


def move_chat_only():
    """Agents on an engine that may only chat move to their first backup, else to the
    local model. -> names of the agents that moved"""
    from app.agents import llm, store
    moved = []
    for a in store.list_agents():
        saved = [f for f in a.get("fallbacks") or [] if isinstance(f, dict) and f.get("provider")]
        backups = [f for f in saved if not llm.chat_only(f["provider"])]
        fields = {}
        if llm.chat_only(a.get("provider")):
            first = backups.pop(0) if backups else {"provider": llm.local_default()}
            fields.update(provider=first["provider"], model=first.get("model") or None, fallbacks=backups)
            moved.append(a["name"])
        elif len(backups) < len(saved):
            fields["fallbacks"] = backups
        if fields:
            store.save_agent({"id": a["id"], **fields})
    if moved:
        from app.services import audit_log
        from app.workflows.notify import notify
        audit_log.record("engine.chat_only", {"agents": moved})
        notify("Antigravity now answers in chats only",
               "Google's terms may not allow it as the model behind agents. These agents moved to their backup engine or "
               "your local model: " + ", ".join(moved) + ". You can choose another engine on the Agents page.",
               "warning", "system", "agents")
    return moved


def _needed():
    from app.agents import store
    from app.core.config import DATA_DIR
    for a in store.list_agents():
        if a.get("provider") == OLD or OLD in json.dumps(a.get("fallbacks") or []):
            return True
    for name in FILES:
        try:
            if f'"{OLD}"' in (DATA_DIR / name).read_text():
                return True
        except (OSError, ValueError):
            pass
    return False


def _tell(unset, files):
    """One notification per change; the same open question is not repeated at every start."""
    from app.workflows import store as wf
    from app.workflows.notify import notify
    parts = []
    if unset:
        parts.append("These agents need a new engine (until then a backup or your local model answers): "
                     + ", ".join(unset) + ".")
    if files:
        parts.append("Updated settings: " + ", ".join(re.sub(r"[-.]", " ", f.removesuffix(".json")) for f in files) + ".")
    title, body = "Gemini CLI was removed", " ".join(parts)
    if not body or wf.q1("SELECT id FROM notifications WHERE title=? AND body=?", (title, body)):
        return
    notify(title, body, "warning" if unset else "info", "system", "agents")


def migrate():
    """Runs at every start and after a settings import; does nothing once all is moved."""
    move_chat_only()
    if not _needed():
        return None
    new = replacement()
    files = _migrate_files(new)
    unset = _migrate_agents()
    if files:
        from app.services import audit_log
        audit_log.record("engine.retired", {"engine": OLD, "replacement": new,
                                            "without_engine": unset, "files": files})
    _tell(unset, files)
    return {"replacement": new, "without_engine": unset, "files": files}
