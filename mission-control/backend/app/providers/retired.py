"""Engines that were removed from the app, and what replaces them.

Gemini CLI was removed: Google moved personal accounts to Antigravity CLI. Saved
settings that still name it move to Antigravity when that is installed. When it is
not, chats and rules go back to Auto, and an agent keeps the old name as "no engine
chosen": its runs say so, use its backup engine, and the Agents page asks for a new one.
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
        "Pick another engine, or install Antigravity CLI on the Connections page.")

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


def current(opt):
    """{"provider", "model"} with a removed engine swapped for its replacement.
    Gemini CLI model names mean nothing to Antigravity, so its default is used."""
    if opt.get("provider") != OLD:
        return opt
    new = replacement()
    return {"provider": new, "model": None} if new else opt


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
            fixed = _swap(data, new, unset)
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


def _migrate_agents(new):
    """-> (names moved to Antigravity, names left without an engine)"""
    from app.agents import store
    moved, unset = [], []
    for a in store.list_agents():
        fields = {}
        if a.get("provider") == OLD:
            if new:
                fields.update(provider=new, model=None)
                moved.append(a["name"])
            else:
                unset.append(a["name"])
        backups = a.get("fallbacks") or []
        if any(isinstance(f, dict) and f.get("provider") == OLD for f in backups):
            fields["fallbacks"] = _swap(backups, new, DROP)
        if fields:
            store.save_agent({"id": a["id"], **fields})
    return moved, unset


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


def _tell(moved, unset, files):
    """One notification per change; the same open question is not repeated at every start."""
    from app.workflows import store as wf
    from app.workflows.notify import notify
    parts = []
    if moved:
        parts.append("Moved to Antigravity CLI: " + ", ".join(moved) + ".")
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
    if not _needed():
        return None
    new = replacement()
    files = _migrate_files(new)
    moved, unset = _migrate_agents(new)
    if moved or files:
        from app.services import audit_log
        audit_log.record("engine.retired", {"engine": OLD, "replacement": new, "agents": moved,
                                            "without_engine": unset, "files": files})
    _tell(moved, unset, files)
    return {"replacement": new, "agents": moved, "without_engine": unset, "files": files}
