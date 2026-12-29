"""170G-J: packages for agents, workflows and skills, with verification.

Package file (*.laios.json):
  {"package": {...}, "sha256": "<hex of the canonical package>",
   "signature": {"key_id": "...", "sig": "<base64 ed25519>"}}   # signature optional

package = {"format": "laios-package/1", "id", "name", "version", "kind": agent|workflow|skill|bundle,
           "publisher", "description", "contents": {"agents": [...], "workflows": [...], "skills": [...]}}

Sources: built-in packages ship with Mac Local AI OS (mission-control/marketplace/packages),
the ready-made library (mission-control/marketplace/library/agents.json and skills.json, one
entry per agent or skill, turned into built-in packages "agent-<id>" / "skill-<id>" here),
and imported ones are kept in data/packages/. Before anything is installed the package is
checked (170J): checksum, signature against trusted publisher keys, schema, known tools
and node types, and the permissions it needs are listed for the user to confirm.
"""
import base64
import hashlib
import json
import os
import re
import time
from pathlib import Path

from app.core.config import DATA_DIR
from app.usage import ed25519

BUILTIN_DIR = Path(os.environ.get("LOCAL_AI_MARKETPLACE_DIR") or Path(__file__).resolve().parents[3] / "marketplace") / "packages"
LIBRARY_DIR = BUILTIN_DIR.parent / "library"
IMPORT_DIR = DATA_DIR / "packages"
STATE_FILE = DATA_DIR / "packages-installed.json"
KEYS_FILE = DATA_DIR / "trusted-keys.json"
ID_RE = re.compile(r"^[a-z0-9][a-z0-9-]{1,59}$")
VER_RE = re.compile(r"^\d+\.\d+\.\d+$")
MAX_BYTES = 512_000
RISKY_TOOLS = {"run_shell": "run shell commands (sandboxed)", "run_python": "run Python code (sandboxed)",
               "write_file": "change files in its workspace", "edit_file": "change files in its workspace",
               "ssh": "run commands on other machines over SSH", "http_get": "read web pages",
               "web_search": "search the web", "cve_lookup": "query vulnerability databases",
               "delegate": "give tasks to other agents", "send_message": "message other agents",
               "mac_control": "click and type in an app on your Mac (asks you first)"}


class PackageError(Exception):
    pass


def canonical(pkg):
    return json.dumps(pkg, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()


# ---- keys ------------------------------------------------------------------------------

def trusted_keys():
    keys = {}
    for f in (BUILTIN_DIR.parent / "trusted-keys.json", KEYS_FILE):
        try:
            for k in json.loads(f.read_text()):
                keys[k["key_id"]] = {**k, "builtin": f != KEYS_FILE}
        except (OSError, ValueError, KeyError, TypeError):
            continue
    return keys


def add_key(key_id, public_b64, name):
    if not re.fullmatch(r"[a-z0-9][a-z0-9_.-]{1,39}", key_id or ""):
        raise PackageError("Key id: lowercase letters, digits, . _ -")
    try:
        if len(base64.b64decode(public_b64, validate=True)) != 32:
            raise ValueError
    except ValueError:
        raise PackageError("Public key must be 32 bytes, base64")
    try:
        own = json.loads(KEYS_FILE.read_text())
    except (OSError, ValueError):
        own = []
    own = [k for k in own if k["key_id"] != key_id] + [{"key_id": key_id, "public": public_b64, "name": str(name)[:60]}]
    KEYS_FILE.parent.mkdir(parents=True, exist_ok=True)
    KEYS_FILE.write_text(json.dumps(own, indent=1))
    os.chmod(KEYS_FILE, 0o600)


def remove_key(key_id):
    try:
        own = json.loads(KEYS_FILE.read_text())
    except (OSError, ValueError):
        own = []
    KEYS_FILE.write_text(json.dumps([k for k in own if k["key_id"] != key_id], indent=1))


def sign_file(doc, key_id, secret):
    """For publishers (tools/sign-package.py): adds sha256 and signature."""
    data = canonical(doc["package"])
    return {"package": doc["package"], "sha256": hashlib.sha256(data).hexdigest(),
            "signature": {"key_id": key_id, "sig": base64.b64encode(ed25519.sign(secret, data)).decode()}}


# ---- verification (170J) ---------------------------------------------------------------

def known_tools():
    from app.agents import tools
    return set(tools.TOOLS)


def node_types():
    from app.workflows.engine import NODE_TYPES
    return set(NODE_TYPES)


def verify(doc, builtin=False):
    """Returns (package, report). Raises PackageError when the package must not be installed."""
    if not isinstance(doc, dict) or not isinstance(doc.get("package"), dict):
        raise PackageError("Not a Mac Local AI OS package")
    pkg = doc["package"]
    data = canonical(pkg)
    if len(data) > MAX_BYTES:
        raise PackageError("Package is too large")
    if pkg.get("format") != "laios-package/1":
        raise PackageError("Unknown package format")
    if not ID_RE.fullmatch(str(pkg.get("id") or "")) or not VER_RE.fullmatch(str(pkg.get("version") or "")):
        raise PackageError("Invalid package id or version")
    if pkg.get("kind") not in ("agent", "workflow", "skill", "bundle"):
        raise PackageError("Invalid package kind")
    checks = []
    digest = hashlib.sha256(data).hexdigest()
    if doc.get("sha256") != digest:
        raise PackageError("Checksum does not match: the package was changed or damaged")
    checks.append({"check": "Checksum (SHA-256) matches", "ok": True})

    trust = "builtin" if builtin else "unsigned"
    sig = doc.get("signature")
    if sig:
        key = trusted_keys().get(str(sig.get("key_id")))
        try:
            raw = base64.b64decode(str(sig.get("sig")), validate=True)
        except ValueError:
            raw = b""
        if key and ed25519.verify(base64.b64decode(key["public"]), data, raw):
            trust = "verified"
            checks.append({"check": f"Signed by trusted publisher “{key.get('name') or key['key_id']}”", "ok": True})
        elif key:
            raise PackageError("Signature is invalid: do not install this package")
        else:
            checks.append({"check": f"Signed with unknown key “{sig.get('key_id')}”", "ok": False})
    elif builtin:
        checks.append({"check": "Ships with Mac Local AI OS", "ok": True})
    else:
        checks.append({"check": "Not signed: only install if you trust where it came from", "ok": False})

    c = pkg.get("contents") or {}
    agents, workflows, skills = c.get("agents") or [], c.get("workflows") or [], c.get("skills") or []
    if not (agents or workflows or skills):
        raise PackageError("Package is empty")
    tools_ok, types_ok = known_tools(), node_types()
    perms, risky = set(), []
    for a in agents:
        if not ID_RE.fullmatch(str(a.get("ref") or "")) or not a.get("name"):
            raise PackageError("Each agent needs a ref and a name")
        unknown = [t for t in a.get("tools") or [] if t not in tools_ok]
        if unknown:
            raise PackageError(f"Agent {a['name']} uses unknown tools: {', '.join(unknown)}")
        for t in a.get("tools") or []:
            if t in RISKY_TOOLS:
                perms.add(RISKY_TOOLS[t])
        if a.get("network"):
            perms.add("network access from its sandbox")
        if a.get("approval_mode") == "none":
            risky.append(f"Agent {a['name']} runs tools without asking for approval")
        if a.get("provider") not in (None, "", "splash"):
            perms.add(f"use the provider “{a['provider']}”")
    for w in workflows:
        d = w.get("definition") or {}
        if not w.get("name") or not isinstance(d.get("nodes"), list) or not isinstance(d.get("edges"), list):
            raise PackageError("Each workflow needs a name, nodes and edges")
        for n in d["nodes"]:
            if n.get("type") not in types_ok:
                raise PackageError(f"Unknown workflow step type: {n.get('type')}")
            if n["type"] == "shell":
                perms.add("run shell commands in a workflow (sandboxed)")
            if n["type"] == "http":
                perms.add(f"call {str((n.get('config') or {}).get('url') or 'a URL')[:80]}")
            if n["type"] == "trigger" and (n.get("config") or {}).get("schedule"):
                perms.add(f"run on a schedule ({n['config']['schedule']})")
    for s in skills:
        if not ID_RE.fullmatch(str(s.get("id") or "")) or not s.get("instructions"):
            raise PackageError("Each skill needs an id and instructions")
        unknown = [t for t in s.get("tools") or [] if t not in tools_ok]
        if unknown:
            raise PackageError(f"Skill {s.get('name')} uses unknown tools: {', '.join(unknown)}")
        for t in s.get("tools") or []:
            if t in RISKY_TOOLS:
                perms.add(RISKY_TOOLS[t] + " (added to the agents you choose)")
    checks.append({"check": "Contents are valid (known tools and step types)", "ok": True})
    return pkg, {"trust": trust, "sha256": digest, "checks": checks, "permissions": sorted(perms), "warnings": risky}


# ---- catalog ---------------------------------------------------------------------------

# ---- ready-made library -------------------------------------------------------------------

MODELS = ("local", "strong")
LIB_FIELDS = ("icon", "examples", "model", "suggested_agents", "library")


def library_entries():
    """(kind, entry) for every agent and skill in marketplace/library."""
    out = []
    for kind, name in (("agent", "agents.json"), ("skill", "skills.json")):
        try:
            items = json.loads((LIBRARY_DIR / name).read_text()).get("items") or []
        except (OSError, ValueError, AttributeError):
            continue
        out += [(kind, e) for e in items if isinstance(e, dict)]
    return out


def library_package(kind, e):
    """One library entry as a package document (built-in, checksum computed here)."""
    from app.agents.defaults import COMMON
    base = {k: e[k] for k in ("name", "description") if k in e}
    if kind == "agent":
        agent = {"ref": e.get("id"), "kind": "worker", "role": e.get("role", ""), **base,
                 "instructions": f"{e.get('instructions', '').strip()} {COMMON}".strip(),
                 "tools": list(e.get("tools") or []), "approval_mode": "dangerous",
                 "max_steps": int(e.get("max_steps") or 20)}
        contents = {"agents": [agent]}
    else:
        contents = {"skills": [{"id": e.get("id"), **base, "tools": list(e.get("tools") or []),
                                "instructions": e.get("instructions", "")}]}
    pkg = {"format": "laios-package/1", "publisher": "Mac Local AI OS", "id": f"{kind}-{e.get('id')}",
           "name": e.get("name") or e.get("id"), "version": e.get("version") or "1.0.0", "kind": kind,
           "category": e.get("category") or "General", "tags": list(e.get("tags") or []),
           "description": e.get("description") or "", "contents": contents, "library": True,
           "icon": e.get("icon") or kind, "examples": [str(x) for x in (e.get("examples") or [])][:6],
           "model": e.get("model") if e.get("model") in MODELS else "local"}
    if kind == "skill":
        pkg["suggested_agents"] = [str(a) for a in (e.get("agents") or [])]
    return {"package": pkg, "sha256": hashlib.sha256(canonical(pkg)).hexdigest()}


def _docs():
    """(label, document or None, builtin, error) for every package source."""
    out = []
    for folder, builtin in ((BUILTIN_DIR, True), (IMPORT_DIR, False)):
        try:
            files = sorted(folder.glob("*.laios.json"))
        except OSError:
            continue
        for f in files:
            try:
                out.append((f.name, json.loads(f.read_text()), builtin, None))
            except (OSError, ValueError) as exc:
                out.append((f.name, None, builtin, str(exc)))
    for kind, e in library_entries():
        try:
            out.append((f"library:{kind}-{e.get('id')}", library_package(kind, e), True, None))
        except Exception as exc:  # noqa: BLE001 - a bad entry must not hide the others
            out.append((f"library:{kind}-{e.get('id')}", None, True, str(exc)))
    return out


def state():
    try:
        return json.loads(STATE_FILE.read_text())
    except (OSError, ValueError):
        return {}


def _save_state(s):
    STATE_FILE.parent.mkdir(parents=True, exist_ok=True)
    STATE_FILE.write_text(json.dumps(s, indent=1))
    os.chmod(STATE_FILE, 0o600)


def vkey(v):
    return tuple(int(x) for x in v.split("."))


def catalog():
    items = {}
    inst = state()
    for label, doc, builtin, err in _docs():
        try:
            if err:
                raise PackageError(err)
            pkg, rep = verify(doc, builtin)
        except PackageError as exc:
            items.setdefault(label, {"id": label, "name": label, "error": str(exc), "source": "built-in" if builtin else "imported"})
            continue
        cur = items.get(pkg["id"])
        if cur and not cur.get("error") and vkey(cur["version"]) >= vkey(pkg["version"]):
            continue
        c = pkg["contents"]
        items[pkg["id"]] = {
            "id": pkg["id"], "name": pkg["name"], "version": pkg["version"], "kind": pkg["kind"],
            "publisher": pkg.get("publisher") or "unknown", "description": pkg.get("description") or "",
            "category": pkg.get("category") or "General", "tags": pkg.get("tags") or [],
            "source": "built-in" if builtin else "imported", "file": label, **rep,
            **{k: pkg[k] for k in LIB_FIELDS if k in pkg},
            "counts": {"agents": len(c.get("agents") or []), "workflows": len(c.get("workflows") or []),
                       "skills": len(c.get("skills") or [])},
            "contents": {"agents": [{"name": a["name"], "role": a.get("role", ""), "tools": a.get("tools", []),
                                     "instructions": a.get("instructions", ""),
                                     "description": a.get("description") or pkg.get("description") or "",
                                     "max_steps": a.get("max_steps")} for a in c.get("agents") or []],
                         "workflows": [{"name": w["name"], "description": w.get("description", ""),
                                        "steps": len(w["definition"]["nodes"])} for w in c.get("workflows") or []],
                         "skills": [{"id": s["id"], "name": s.get("name") or s["id"], "description": s.get("description", ""),
                                     "tools": s.get("tools", []), "instructions": s.get("instructions", "")}
                                    for s in c.get("skills") or []]},
            "installed": inst.get(pkg["id"], {}).get("version"),
            "created": inst.get(pkg["id"], {}).get("created") if pkg["id"] in inst else None,
        }
    for v in items.values():
        if v.get("installed") and v.get("version"):
            v["update"] = vkey(v["version"]) > vkey(v["installed"])
    return sorted(items.values(), key=lambda x: (x.get("category", ""), x.get("name", "")))


def load(pkg_id):
    best = None
    for _label, doc, builtin, err in _docs():
        if err or (doc.get("package") or {}).get("id") != pkg_id:
            continue
        pkg, rep = verify(doc, builtin)
        if not best or vkey(pkg["version"]) > vkey(best[0]["version"]):
            best = (pkg, rep)
    if not best:
        raise KeyError(pkg_id)
    return best


def import_package(doc):
    pkg, rep = verify(doc)
    IMPORT_DIR.mkdir(parents=True, exist_ok=True)
    (IMPORT_DIR / f"{pkg['id']}-{pkg['version']}.laios.json").write_text(json.dumps(doc, indent=1, ensure_ascii=False))
    return pkg, rep


# ---- install (170H/I) --------------------------------------------------------------------

SKILL_RE = r"\n?<!-- skill:{id} -->.*?<!-- /skill:{id} -->\n?"


def _apply_skill(agent, skill, add=True):
    from app.agents import store
    body = agent.get("instructions") or ""
    body = re.sub(SKILL_RE.format(id=re.escape(skill["id"])), "\n", body, flags=re.S).strip()
    tools = list(agent.get("tools") or [])
    if add:
        body += f"\n\n<!-- skill:{skill['id']} -->\n## Skill: {skill.get('name') or skill['id']}\n{skill['instructions'].strip()}\n<!-- /skill:{skill['id']} -->"
        tools += [t for t in skill.get("tools") or [] if t not in tools]
    store.save_agent({**agent, "instructions": body.strip(), "tools": tools})


def install(pkg_id, skill_agents=None, allow_unsigned=False):
    from app.agents import store as astore
    from app.workflows import store as wstore
    pkg, rep = load(pkg_id)
    if rep["trust"] == "unsigned" and not allow_unsigned:
        raise PackageError("This package is not signed. Confirm that you trust it to install.")
    st = state()
    prev = st.get(pkg_id, {}).get("created", {})
    created = {"agents": {}, "workflows": {}, "skills": {}}
    c = pkg["contents"]
    for a in c.get("agents") or []:
        aid = prev.get("agents", {}).get(a["ref"])
        if not aid or not astore.get_agent(aid):
            base, n = a["ref"], 2
            aid = base
            while astore.get_agent(aid):
                aid, n = f"{base}-{n}", n + 1
        fields = {k: a[k] for k in ("name", "kind", "role", "description", "instructions", "provider", "model", "temperature",
                                    "max_tokens", "reasoning", "tools", "allowed_hosts", "max_steps", "max_seconds",
                                    "token_budget", "approval_mode", "network") if k in a}
        fields.setdefault("approval_mode", "dangerous")
        if not fields.get("provider"):
            # the local engine this Mac already uses for its agents (not always Splash)
            from app.agents.llm import local_default
            fields["provider"] = local_default()
        astore.save_agent({"id": aid, **fields, "builtin": False})
        created["agents"][a["ref"]] = aid
    for w in c.get("workflows") or []:
        from app.workflows.api import save_version
        from app.workflows.engine import engine, validate
        defn = json.loads(json.dumps(w["definition"]))
        # agents of this package are referenced as "pkg:<ref>"
        for n in defn["nodes"]:
            cfg = n.get("config") or {}
            if str(cfg.get("agent_id", "")).startswith("pkg:"):
                cfg["agent_id"] = created["agents"].get(cfg["agent_id"][4:], cfg["agent_id"][4:])
        validate(defn)
        key = w.get("ref") or re.sub(r"[^a-z0-9]+", "-", w["name"].lower()).strip("-")[:40]
        wid = prev.get("workflows", {}).get(key)
        if not wid or not wstore.get_workflow(wid):
            base, n = key, 2
            wid = base
            while wstore.q1("SELECT id FROM workflows WHERE id=?", (wid,)):
                wid, n = f"{base}-{n}", n + 1
            wstore.insert("workflows", {"id": wid, "name": w["name"], "description": w.get("description", ""),
                                        "enabled": False, "version": 1, "created_at": wstore.now(), "updated_at": wstore.now()})
            save_version(wid, defn, "marketplace", f"installed {pkg_id} {pkg['version']}")
        else:
            save_version(wid, defn, "marketplace", f"updated to {pkg_id} {pkg['version']}")
        engine.reschedule(wid)
        created["workflows"][key] = wid
    if skill_agents is None:
        # one-click Add: the agents the skill is made for, if they exist here
        skill_agents = [a for a in pkg.get("suggested_agents") or [] if astore.get_agent(a)]
    targets = skill_agents
    for s in c.get("skills") or []:
        applied = []
        for aid in prev.get("skills", {}).get(s["id"], []):
            ag = astore.get_agent(aid)
            if ag and aid not in targets:  # the user took this agent out of the choice
                _apply_skill(ag, s, False)
        for aid in targets:
            ag = astore.get_agent(aid)
            if ag:
                _apply_skill(ag, s, True)
                applied.append(aid)
        created["skills"][s["id"]] = applied
    st[pkg_id] = {"version": pkg["version"], "installed_at": time.time(), "trust": rep["trust"], "created": created}
    _save_state(st)
    return st[pkg_id]


def uninstall(pkg_id):
    from app.agents import store as astore
    from app.workflows import store as wstore
    st = state()
    rec = st.pop(pkg_id, None)
    if not rec:
        raise KeyError(pkg_id)
    cr = rec.get("created", {})
    try:
        pkg, _ = load(pkg_id)
        skills = {s["id"]: s for s in pkg["contents"].get("skills") or []}
    except (KeyError, PackageError):
        skills = {}
    for sid, agents in cr.get("skills", {}).items():
        for aid in agents:
            ag = astore.get_agent(aid)
            if ag:
                _apply_skill(ag, skills.get(sid, {"id": sid, "instructions": ""}), False)
    for aid in cr.get("agents", {}).values():
        if astore.get_agent(aid) and not astore.list_tasks(status=list(astore.ACTIVE), agent_id=aid, limit=1):
            astore.ex("DELETE FROM agents WHERE id=? AND builtin=0", (aid,))
    for wid in cr.get("workflows", {}).values():
        if wstore.get_workflow(wid):
            from app.workflows.engine import engine
            for r in wstore.q("SELECT id FROM runs WHERE workflow_id=? AND status IN ('running','waiting')", (wid,)):
                engine.cancel(r["id"], "uninstall")
            wstore.ex("DELETE FROM workflows WHERE id=?", (wid,))
    _save_state(st)
    return rec
