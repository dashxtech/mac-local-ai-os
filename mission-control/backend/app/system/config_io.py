"""171J: configuration export and import.

The export is one JSON file with the settings of this Mac: providers and
connections (names only, never keys), policies, presets, prices, budgets,
alerts, backups, layout, search, plus agent and workflow definitions.
Never included: API keys or the vault, users and passwords, LAN certificates,
conversations, documents, agent memory, logs. Import shows a preview first and
keeps a copy of every file it replaces.
"""
import json
import shutil
import time

from app.core.config import DATA_DIR
from app.system import version

FORMAT = "mac-local-ai-os-config"
SETTINGS = {
    "alert-rules.json": "Alert rules",
    "backup-settings.json": "Backup schedule",
    "budgets.json": "Budgets",
    "city-layout.json": "Bot City layout",
    "cli-settings.json": "Claude Code / Codex program paths",
    "connections.json": "Connections (no keys)",
    "currency.json": "Currency",
    "knowledge-settings.json": "Knowledge settings",
    "monitoring-settings.json": "History settings",
    "notification-settings.json": "Notification settings",
    "policies.json": "Security policies",
    "presets.json": "Model presets",
    "pricing.json": "Model prices",
    "projects.json": "Projects",
    "search-settings.json": "Web search",
    "services.json": "Service checks",
    "subscriptions.json": "Subscriptions",
    "trusted-keys.json": "Trusted package keys",
}
AGENT_SKIP = {"memory", "created_at", "updated_at", "paused"}
BACKUP_DIR = DATA_DIR / "config-import-backups"


def _read(name):
    try:
        return json.loads((DATA_DIR / name).read_text())
    except (OSError, ValueError):
        return None


def export():
    from app.agents import store as agents
    from app.workflows import store as wf
    settings = {n: v for n in SETTINGS if (v := _read(n)) is not None}
    agent_defs = [{k: v for k, v in a.items() if k not in AGENT_SKIP} for a in agents.list_agents()]
    flows = []
    for w in wf.q("SELECT id FROM workflows ORDER BY name"):
        full = wf.get_workflow(w["id"])
        flows.append({"id": full["id"], "name": full["name"], "description": full["description"],
                      "enabled": bool(full["enabled"]), "definition": full["definition"]})
    return {"format": FORMAT, "app_version": version.current(), "created": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
            "settings": settings, "agents": agent_defs, "workflows": flows}


def _check(doc):
    if not isinstance(doc, dict) or doc.get("format") != FORMAT:
        raise ValueError("This is not a Mac Local AI OS configuration file")
    if not isinstance(doc.get("settings", {}), dict):
        raise ValueError("Broken file: settings")
    unknown = [n for n in doc.get("settings", {}) if n not in SETTINGS]
    if unknown:
        raise ValueError("Unexpected items in the file: " + ", ".join(unknown[:5]))


def preview(doc):
    from app.agents import store as agents
    from app.workflows import store as wf
    _check(doc)
    items = []
    for name, value in doc.get("settings", {}).items():
        cur = _read(name)
        items.append({"kind": "setting", "id": name, "label": SETTINGS[name],
                      "change": "new" if cur is None else ("same" if cur == value else "replace")})
    for a in doc.get("agents", []):
        if not isinstance(a, dict) or not a.get("id") or not a.get("name"):
            raise ValueError("Broken file: agent without id or name")
        cur = agents.get_agent(a["id"])
        same = cur and all(cur.get(k) == v for k, v in a.items())
        items.append({"kind": "agent", "id": a["id"], "label": a["name"],
                      "change": "new" if not cur else ("same" if same else "replace")})
    for w in doc.get("workflows", []):
        if not isinstance(w, dict) or not w.get("id") or not isinstance(w.get("definition"), dict):
            raise ValueError("Broken file: workflow without id or definition")
        cur = wf.get_workflow(w["id"])
        same = cur and cur["definition"] == w["definition"] and cur["name"] == w["name"]
        items.append({"kind": "workflow", "id": w["id"], "label": w["name"],
                      "change": "new" if not cur else ("same" if same else "replace")})
    return {"app_version": doc.get("app_version"), "created": doc.get("created"), "items": items,
            "changes": sum(1 for i in items if i["change"] != "same")}


def apply(doc, selected=None, by="admin"):
    from app.agents import store as agents
    from app.workflows import store as wf
    from app.workflows.api import save_version
    plan = preview(doc)
    pick = set(selected) if selected is not None else None
    todo = [i for i in plan["items"] if i["change"] != "same" and (pick is None or f"{i['kind']}:{i['id']}" in pick)]
    stamp = time.strftime("%Y%m%d-%H%M%S")
    keep = BACKUP_DIR / stamp
    done = []
    for i in todo:
        if i["kind"] == "setting":
            src = DATA_DIR / i["id"]
            if src.exists():
                keep.mkdir(parents=True, exist_ok=True)
                shutil.copy2(src, keep / i["id"])
            tmp = src.with_suffix(".import-tmp")
            tmp.write_text(json.dumps(doc["settings"][i["id"]], indent=2))
            tmp.replace(src)
        elif i["kind"] == "agent":
            a = next(x for x in doc["agents"] if x["id"] == i["id"])
            agents.save_agent({k: v for k, v in a.items() if k not in AGENT_SKIP})
        else:
            w = next(x for x in doc["workflows"] if x["id"] == i["id"])
            if not wf.q1("SELECT id FROM workflows WHERE id=?", (w["id"],)):
                wf.insert("workflows", {"id": w["id"], "name": w["name"], "description": w.get("description", ""),
                                        "enabled": False, "version": 0, "created_at": wf.now(), "updated_at": wf.now()})
            else:
                wf.update("workflows", {"id": w["id"]}, {"name": w["name"], "description": w.get("description", "")})
            save_version(w["id"], w["definition"], by, "imported")
        done.append(i)
    from app.providers import retired
    retired.migrate()   # an older export may still name a removed engine
    return {"applied": done, "kept_copies": str(keep) if keep.exists() else None}
