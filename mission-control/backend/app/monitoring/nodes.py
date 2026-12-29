"""169L/M: remote nodes.

A node (another Mac, a Linux server, a Proxmox VM ...) runs
node-agent/local_ai_node.py. It enrolls once with a short-lived code shown in
the UI and gets its own token (only a hash is stored here). It then reports
resources, models and services every 15 s over the HTTPS LAN listener.

Nodes that serve an OpenAI-compatible API (Ollama, llama.cpp, vLLM, LM Studio)
become local connections automatically ("conn:node-<id>"), and "conn:node-auto"
picks the best online node for the requested model (169M).
"""
import base64
import hashlib
import hmac
import ipaddress
import json
import re
import secrets
import shutil
import subprocess
import threading
import time
from pathlib import Path
from urllib.parse import urlparse

from app.core.config import DATA_DIR

NODES_FILE = DATA_DIR / "nodes.json"
ONLINE_SECONDS = 60
CODE_TTL = 2 * 3600
CODE_KEEP = 24 * 3600  # expired codes are remembered this long, to say so instead of "invalid"
_lock = threading.RLock()


def _hash(value):
    return hashlib.sha256(value.encode()).hexdigest()


def load():
    try:
        d = json.loads(NODES_FILE.read_text())
    except (OSError, ValueError):
        d = {}
    return {"nodes": d.get("nodes", {}), "codes": d.get("codes", {})}


def save(d):
    NODES_FILE.parent.mkdir(parents=True, exist_ok=True)
    tmp = NODES_FILE.with_suffix(".tmp")
    tmp.write_text(json.dumps(d, indent=1))
    tmp.chmod(0o600)
    tmp.replace(NODES_FILE)


def new_code():
    code = "-".join(secrets.token_hex(2).upper() for _ in range(3))
    with _lock:
        d = load()
        now = time.time()
        d["codes"] = {h: exp for h, exp in d["codes"].items() if exp > now - CODE_KEEP}
        d["codes"][_hash(code)] = now + CODE_TTL
        save(d)
    return code, now + CODE_TTL, _hash(code)[:12]


def pairing_open():
    """True while a code from Add node can still be used."""
    now = time.time()
    return any(exp > now for exp in load()["codes"].values())


def slug(name):
    return (re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-") or "node")[:30]


def private_url(url):
    try:
        u = urlparse(url)
        if u.scheme not in ("http", "https") or not u.hostname or u.username:
            return False
        host = u.hostname
        if host.endswith(".local"):
            return True
        ip = ipaddress.ip_address(host)
        return ip.is_private or ip.is_loopback
    except ValueError:
        return False


def register(code, name, info, token=None):
    """One-time code -> (node id, new token). With the token of a node that still
    exists, that node is kept (the agent was installed again)."""
    with _lock:
        d = load()
        h = _hash(code.strip().upper())
        exp = d["codes"].get(h)
        if not exp:
            raise PermissionError("This code was already used or is not valid. Copy a new command from Nodes > Add node.")
        if exp < time.time():
            raise PermissionError(f"This code has expired (it works for {CODE_TTL // 3600} hours). "
                                  "Copy a new command from Nodes > Add node.")
        del d["codes"][h]
        nid = authenticate(token)
        old = d["nodes"].get(nid) if nid else None
        if not old:
            base = slug(name)
            nid, n = base, 2
            while nid in d["nodes"]:
                nid, n = f"{base}-{n}", n + 1
            old = {"name": name[:60], "created": time.time(), "enabled": True}
        token = secrets.token_urlsafe(32)
        d["nodes"][nid] = {**old, "id": nid, "token_hash": _hash(token), "last_seen": time.time(),
                           # lets the Add node window see which node used its code
                           "enroll_id": h[:12], "info": clean_info(info)}
        save(d)
    return nid, token


def authenticate(token):
    if not token:
        return None
    h = _hash(token)
    for nid, node in load()["nodes"].items():
        if hmac.compare_digest(node.get("token_hash", ""), h):
            return nid
    return None


def clean_info(info):
    info = info if isinstance(info, dict) else {}
    out = {}
    for k in ("hostname", "os", "arch", "agent_version", "cpu_count", "engine_local_only", "update_error"):
        if isinstance(info.get(k), (str, int, float)):
            out[k] = info[k] if not isinstance(info[k], str) else info[k][:120]
    for k in ("cpu_percent", "load_1m", "mem_total_bytes", "mem_available_bytes", "disk_total_bytes",
              "disk_free_bytes", "uptime_seconds"):
        v = info.get(k)
        if isinstance(v, (int, float)) and not isinstance(v, bool):
            out[k] = v
    gpus = []
    for g in (info.get("gpus") or [])[:8]:
        if isinstance(g, dict):
            gpus.append({k: g.get(k) for k in ("name", "memory_total_mib", "memory_used_mib", "utilization_percent", "temperature_c")
                         if isinstance(g.get(k), (str, int, float))})
    out["gpus"] = gpus
    disks = []
    for x in (info.get("disks") if isinstance(info.get("disks"), list) else [])[:24]:
        if isinstance(x, dict):
            disks.append({k: str(x[k])[:120] for k in ("name", "mount", "state") if x.get(k)}
                         | {k: x[k] for k in ("total_bytes", "free_bytes")
                            if isinstance(x.get(k), (int, float)) and not isinstance(x.get(k), bool)})
    out["disks"] = disks
    out["models"] = [str(m)[:200] for m in (info.get("models") or [])[:200]]
    out["services"] = [{"name": str(s.get("name"))[:60], "active": bool(s.get("active"))}
                       for s in (info.get("services") or [])[:30] if isinstance(s, dict)]
    url = info.get("serve_url")
    out["serve_url"] = url[:300] if isinstance(url, str) and private_url(url) else None
    return out


def heartbeat(nid, info):
    with _lock:
        d = load()
        node = d["nodes"].get(nid)
        if not node:
            raise KeyError(nid)
        node["info"] = clean_info(info)
        node["last_seen"] = time.time()
        save(d)
    answer = {"ok": True, "interval": 15}
    if nid in _agent_updates:
        try:
            answer["update"] = {"version": agent_version(), "sha256": hashlib.sha256(AGENT.read_bytes()).hexdigest()}
        except OSError:
            pass
    return answer


_agent_updates = set()      # nodes whose agent should update itself (you pressed Update)


def request_agent_update(nid, on):
    (_agent_updates.add if on else _agent_updates.discard)(nid)
    if on:
        with _lock:
            d = load()
            if nid in d["nodes"]:
                d["nodes"][nid]["info"].pop("update_error", None)
                save(d)


def public(node):
    online = time.time() - node.get("last_seen", 0) < ONLINE_SECONDS
    return {k: v for k, v in node.items() if k != "token_hash"} | {"online": online and node.get("enabled", True)}


def list_nodes():
    return [public(n) for n in load()["nodes"].values()]


def set_keep(nid, model, keep):
    """Remember (or forget) that a model should stay in the node's memory."""
    with _lock:
        d = load()
        node = d["nodes"].get(nid)
        if not node:
            raise KeyError(nid)
        kept = [m for m in node.get("keep", []) if m != model]
        node["keep"] = [*kept, model] if keep else kept
        save(d)


def update(nid, enabled=None, name=None, main_model=None, kept_only=None, skip_thinking=None):
    with _lock:
        d = load()
        node = d["nodes"].get(nid)
        if not node:
            raise KeyError(nid)
        if enabled is not None:
            node["enabled"] = bool(enabled)
        if name:
            node["name"] = name[:60]
        if main_model is not None:   # "" = no choice
            if main_model and main_model not in node.get("info", {}).get("models", []):
                raise ValueError("The node does not have this model")
            node["main_model"] = main_model or None
        if kept_only is not None:
            node["kept_only"] = kept_only
        if skip_thinking is not None:
            node["skip_thinking"] = skip_thinking
        save(d)
    return public(node)


def remove(nid):
    with _lock:
        d = load()
        if d["nodes"].pop(nid, None) is None:
            raise KeyError(nid)
        save(d)


# ---- 169M: scheduling ---------------------------------------------------------------

def score(node, model=None):
    """Higher is better; None = cannot take the work."""
    info = node.get("info", {})
    if not node["online"] or not info.get("serve_url"):
        return None, "offline or no inference endpoint"
    if model and model not in offered(node):
        return None, f"does not have {model}"
    s = 100.0
    reasons = []
    cpu = info.get("cpu_percent")
    if isinstance(cpu, (int, float)):
        s -= cpu * 0.5
        reasons.append(f"CPU {cpu:.0f}%")
    total, avail = info.get("mem_total_bytes"), info.get("mem_available_bytes")
    if total and avail is not None:
        free_pct = 100 * avail / total
        s += free_pct * 0.3
        reasons.append(f"{free_pct:.0f}% memory free")
    for g in info.get("gpus", []):
        util = g.get("utilization_percent")
        if isinstance(util, (int, float)):
            s -= util * 0.4
            reasons.append(f"GPU {util:.0f}%")
    from app.monitoring import node_memory
    if model and model in node_memory.loaded(node["id"]):
        s += 60
        reasons.append("model already in memory")
    return round(s, 1), ", ".join(reasons) or "online"


def pick(model=None):
    ranking = []
    for n in list_nodes():
        sc, why = score(n, model)
        ranking.append({"id": n["id"], "name": n["name"], "score": sc, "reason": why})
    ranking.sort(key=lambda r: (r["score"] is None, -(r["score"] or 0)))
    best = ranking[0] if ranking and ranking[0]["score"] is not None else None
    return {"best": best, "ranking": ranking}


def offered(node):
    """Models to choose from in the app: all, or only the main and kept ones."""
    models = node.get("info", {}).get("models") or []
    chosen = [m for m in dict.fromkeys([node.get("main_model"), *node.get("keep", [])]) if m in models]
    return chosen if node.get("kept_only") and chosen else models


def default_model(node):
    """The main model chosen on the node's card. Without a choice, one that is in memory:
    it answers at once, while loading another takes minutes and can push it out."""
    from app.monitoring import node_memory
    models = offered(node)
    if node.get("main_model") in models:
        return node["main_model"]
    ready = [m for m in node_memory.loaded(node["id"]) if m in models]
    return (ready or models or [None])[0]


def connections():
    """Virtual connections for nodes that serve an OpenAI-compatible API."""
    out = []
    usable = []
    for n in list_nodes():
        info = n.get("info", {})
        if not info.get("serve_url"):
            continue
        conn = {"id": f"node-{n['id']}", "name": f"Node · {n['name']}", "type": "openai_compatible",
                "base_url": info["serve_url"], "secret_ref": None, "local": True, "enabled": n["online"],
                "models": offered(n), "default_model": default_model(n),
                "default_effort": "none" if n.get("skip_thinking") else None,
                "notes": "Managed by Nodes", "managed": "node"}
        out.append(conn)
        if n["online"]:
            usable.append(conn)
    # Nothing to pick from with one node. Saved uses of node-auto still work:
    # connections.get_provider resolves it to that node.
    if len(usable) > 1:
        out.append({"id": "node-auto", "name": "Nodes · best available", "type": "openai_compatible",
                    "base_url": usable[0]["base_url"], "secret_ref": None, "local": True, "enabled": True,
                    "models": sorted({m for c in usable for m in c["models"]}), "default_model": _auto_default(usable),
                    "notes": "Picks the least busy online node that has the model", "managed": "node-auto"})
    return out


def _auto_default(usable):
    from app.monitoring import node_memory
    for c in usable:
        if c["default_model"] in node_memory.loaded(c["id"][len("node-"):]):
            return c["default_model"]
    return None


def resolve_auto(model=None):
    """Connection dict of the best node for this model (169M)."""
    best = pick(model)["best"]
    if not best:
        return None
    return next((c for c in connections() if c["id"] == f"node-{best['id']}"), None)


# ---- one-line installer ---------------------------------------------------------------

AGENT = Path(__file__).resolve().parents[3] / "node-agent" / "local_ai_node.py"
INSTALLER = Path(__file__).resolve().parents[3] / "node-agent" / "install-node.sh"


def agent_version():
    """Version of the agent this app hands out; older nodes get an update hint."""
    try:
        m = re.search(r'^VERSION = "([^"]+)"', AGENT.read_text(), re.M)
        return m.group(1) if m else None
    except OSError:
        return None


def install_script():
    """install-node.sh with this app's CA certificate filled in."""
    from app.services import lan
    ca = lan.cert_files()[2].read_text().strip()
    return INSTALLER.read_text().replace("@@CA_CERTIFICATE@@", ca)


def server_pin():
    """curl --pinnedpubkey value of the LAN certificate. The other machine does not
    trust the private CA yet; the pin makes the first download safe all the same."""
    from app.services import lan
    openssl = shutil.which("openssl") or "/usr/bin/openssl"
    try:
        pem = subprocess.run([openssl, "x509", "-in", str(lan.cert_files()[0]), "-pubkey", "-noout"],
                             capture_output=True, text=True, timeout=10, check=True).stdout
        body = "".join(line for line in pem.splitlines() if line and not line.startswith("-----"))
        return "sha256//" + base64.b64encode(hashlib.sha256(base64.b64decode(body)).digest()).decode()
    except (OSError, ValueError, subprocess.SubprocessError):
        return None


def server_addresses():
    """Addresses of this Mac for other machines. IP addresses come first: many Linux
    servers cannot look up .local names."""
    from app.services import lan
    hosts = lan.settings()["hosts"]
    now = set(lan.detect_hosts())
    return sorted(hosts, key=lambda h: (h not in now, not re.fullmatch(r"[\d.]+", h)))


def reachable(nid):
    """Can this Mac open the node's AI endpoint? (a firewall may be in the way)"""
    node = load()["nodes"].get(nid)
    if not node:
        raise KeyError(nid)
    url = node.get("info", {}).get("serve_url")
    if not url:
        return {"ok": False, "url": None}
    try:
        import httpx
        ok = httpx.get(url.rstrip("/") + "/models", timeout=5, trust_env=False).status_code == 200
    except (httpx.HTTPError, httpx.InvalidURL):
        ok = False
    return {"ok": ok, "url": url}
