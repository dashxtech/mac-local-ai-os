"""169G/H: service management (launchd), health checks, automatic recovery
and a central log viewer.

Services are discovered from launchd plists (no hardcoded paths), so this
works on any Mac. System daemons need root to restart: the one-time script
scripts/install-service-control.sh adds a narrow sudoers rule that allows
only start/stop/restart of the discovered Local AI services.
"""
import asyncio
import json
import os
import plistlib
import pwd
import re
import shutil
import socket
import subprocess
import time
from pathlib import Path
from urllib.parse import urlparse

import httpx
import psutil

from app.core.config import BASE_DIR, DATA_DIR, SPLASH_URL

CONFIG_FILE = DATA_DIR / "services.json"
PLIST_DIRS = [("system", Path("/Library/LaunchDaemons")),
              ("gui", Path.home() / "Library/LaunchAgents"),
              ("gui", Path("/Library/LaunchAgents"))]
PATTERNS = ("com.local.", "splash", "openwebui", "open-webui", "ollama", "lmstudio", "local-ai", "localai")
LAUNCHCTL = "/bin/launchctl"
DEPENDS = {"openwebui": ["splash"]}
NAMES = {"splash": "Splash (LLM server)", "openwebui": "Open WebUI", "ollama": "Ollama",
         "mac-local-ai-os": "Mac Local AI OS (this app)"}
SELF_ID = "mac-local-ai-os"


def run(cmd, timeout=15):
    """Run a command; returns (exit code, combined output). Patched in tests."""
    try:
        p = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
        return p.returncode, (p.stdout + p.stderr).strip()
    except (OSError, subprocess.TimeoutExpired) as exc:
        return 127, str(exc)


def config():
    try:
        c = json.loads(CONFIG_FILE.read_text())
    except (OSError, ValueError):
        c = {}
    return {"services": c.get("services", {}) if isinstance(c.get("services"), dict) else {}}


def save_service_config(sid, values):
    c = config()
    cur = c["services"].get(sid, {})
    for k in ("health_url", "auto_restart"):
        if k in values:
            cur[k] = values[k]
    c["services"][sid] = cur
    CONFIG_FILE.parent.mkdir(parents=True, exist_ok=True)
    CONFIG_FILE.write_text(json.dumps(c, indent=2))
    os.chmod(CONFIG_FILE, 0o600)
    return cur


def short_id(label):
    tail = label.split(".")[-1] if label.startswith("com.") else label
    return re.sub(r"[^a-z0-9_-]", "-", tail.lower())[:40]


def _port_from(pl):
    env = pl.get("EnvironmentVariables") or {}
    if str(env.get("PORT", "")).isdigit():
        return int(env["PORT"])
    args = [str(a) for a in pl.get("ProgramArguments") or []]
    for i, a in enumerate(args):
        if a in ("--port", "-p") and i + 1 < len(args) and args[i + 1].isdigit():
            return int(args[i + 1])
        m = re.match(r"--port=(\d+)$", a)
        if m:
            return int(m.group(1))
    return None


def default_health(sid, pl):
    if sid == "splash":
        return SPLASH_URL.rstrip("/") + "/health"
    port = _port_from(pl)
    if sid == "openwebui":
        return f"http://127.0.0.1:{port or 8080}/health"
    if sid == "ollama":
        return f"http://127.0.0.1:{port or 11434}/api/version"
    if sid == SELF_ID:
        return f"http://127.0.0.1:{os.environ.get('LOCAL_AI_PORT', '8090')}/api/v1/health"
    return f"http://127.0.0.1:{port}/" if port else None


# Default health URLs that were moved to the address the service really listens on
# (e.g. Open WebUI started with --host 192.168.7.55 does not answer on 127.0.0.1).
RESOLVED = {}


def listen_addresses(port):
    """IP addresses something on this Mac listens on for a TCP port (same user, no sudo)."""
    out = set()
    lsof = shutil.which("lsof") or "/usr/sbin/lsof"
    try:
        r = subprocess.run([lsof, "-nP", f"-iTCP:{port}", "-sTCP:LISTEN", "-Fn"],
                           capture_output=True, text=True, timeout=5)
        for line in r.stdout.splitlines():
            if line.startswith("n") and ":" in line:
                host = line[1:].rsplit(":", 1)[0].strip("[]")
                out.add(host)
    except (OSError, subprocess.SubprocessError):
        pass
    return out


def own_addresses(port):
    """Addresses of this Mac on its networks that accept connections on a port. For a
    service of another account: lsof does not show what other users listen on."""
    out = set()
    for addrs in psutil.net_if_addrs().values():
        for a in addrs:
            if a.family != socket.AF_INET or a.address.startswith("127."):
                continue
            with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
                s.settimeout(0.3)
                if s.connect_ex((a.address, port)) == 0:
                    out.add(a.address)
    return out


def better_url(url):
    """The same URL on the address the port is bound to, if it is not loopback."""
    u = urlparse(url)
    if u.hostname not in ("127.0.0.1", "localhost") or not u.port:
        return None
    addrs = listen_addresses(u.port) or own_addresses(u.port)
    if not addrs or addrs & {"*", "127.0.0.1", "::1", "0.0.0.0", "::"}:
        return None
    host = sorted(a for a in addrs if "." in a)[:1] or sorted(addrs)[:1]
    if not host:
        return None
    h = host[0] if "." in host[0] else f"[{host[0]}]"
    return u._replace(netloc=f"{h}:{u.port}").geturl()


def of_another_person(user):
    """A system service that runs for another account of this Mac. It is theirs: its state
    says nothing about this copy, and stopping it here would break it for them."""
    if not user or user == me() or os.geteuid() == 0:
        return False
    try:
        return pwd.getpwnam(user).pw_uid >= 501      # accounts of people; services have lower numbers
    except KeyError:
        return False


def discover():
    found = {}
    for domain, folder in PLIST_DIRS:
        try:
            files = sorted(folder.glob("*.plist"))
        except OSError:
            continue
        for f in files:
            if not any(p in f.name.lower() for p in PATTERNS):
                continue
            try:
                with open(f, "rb") as fh:
                    pl = plistlib.load(fh)
            except (OSError, plistlib.InvalidFileException, ValueError):
                continue
            label = pl.get("Label")
            if not isinstance(label, str):
                continue
            sid = short_id(label)
            if sid in found or (domain == "system" and of_another_person(pl.get("UserName"))):
                continue
            cfg = config()["services"].get(sid, {})
            found[sid] = {
                "id": sid, "label": label, "name": NAMES.get(sid, label), "domain": domain,
                "plist": str(f), "user": pl.get("UserName"),
                "keep_alive": bool(pl.get("KeepAlive")),
                "logs": [p for p in (pl.get("StandardOutPath"), pl.get("StandardErrorPath")) if isinstance(p, str)],
                "health_url": cfg.get("health_url") or RESOLVED.get(sid) or default_health(sid, pl),
                "health_auto": not cfg.get("health_url"),
                "auto_restart": bool(cfg.get("auto_restart", False)),
                "depends_on": DEPENDS.get(sid, []),
            }
    return found


def target(svc):
    return f"system/{svc['label']}" if svc["domain"] == "system" else f"gui/{os.getuid()}/{svc['label']}"


def me():
    return pwd.getpwuid(os.getuid()).pw_name


def has_launchctl():
    return Path(LAUNCHCTL).exists()


def launchd_state(svc):
    if not has_launchctl():
        return {"state": "unknown", "pid": None, "last_exit": None}
    code, out = run([LAUNCHCTL, "print", target(svc)], timeout=5)
    if code != 0:
        return {"state": "not loaded", "pid": None, "last_exit": None}
    state = re.search(r"^\s*state = (\S+)", out, re.M)
    pid = re.search(r"^\s*pid = (\d+)", out, re.M)
    last = re.search(r"last exit code = (-?\d+)", out)
    return {"state": state.group(1) if state else "unknown", "pid": int(pid.group(1)) if pid else None,
            "last_exit": int(last.group(1)) if last else None}


def process_info(pid):
    if not pid:
        return None
    try:
        p = psutil.Process(pid)
        with p.oneshot():
            mem = p.memory_info().rss
            return {"uptime_seconds": max(0, time.time() - p.create_time()), "rss_bytes": mem,
                    "threads": p.num_threads()}
    except (psutil.Error, OSError):
        return None


class Health:
    """Remembers the last health check per service (and failures in a row)."""

    def __init__(self):
        self.last = {}
        self.restarts = {}

    async def check(self, svc, client):
        url = svc.get("health_url")
        if not url:
            return None
        t0 = time.perf_counter()
        try:
            headers = {}
            if svc["id"] == "splash":
                from app.services.native import KEY_FILE
                try:
                    headers["Authorization"] = "Bearer " + KEY_FILE.read_text().strip()
                except OSError:
                    pass
            try:
                r = await client.get(url, headers=headers)
            except httpx.ConnectError:
                alt = better_url(url) if svc.get("health_auto") else None
                if not alt:
                    raise
                r = await client.get(alt, headers=headers)
                RESOLVED[svc["id"]] = svc["health_url"] = alt
            ok = r.status_code < 500
            detail = f"HTTP {r.status_code}"
        except httpx.HTTPError as exc:
            ok, detail = False, type(exc).__name__
        prev = self.last.get(svc["id"], {})
        rec = {"ok": ok, "detail": detail, "latency_ms": round((time.perf_counter() - t0) * 1000, 1),
               "checked_at": time.time(),
               "fails": 0 if ok else prev.get("fails", 0) + 1,
               "since": prev.get("since") if prev.get("ok") == ok and prev.get("since") else time.time()}
        self.last[svc["id"]] = rec
        return rec


health = Health()


def control_ready():
    """True when every system service can be controlled without a password prompt
    (also when there is none: services of your own account never need one)."""
    system = [s for s in discover().values() if s["domain"] == "system"]
    if not system or os.geteuid() == 0:
        return True
    _, out = run(["/usr/bin/sudo", "-n", "-l"], timeout=5)
    rules = " ".join(out.split())
    if "NOPASSWD: ALL" in rules:
        return True
    return all(re.search(r"kickstart -k system/" + re.escape(s["label"]) + r"(?![\w.-])", rules) for s in system)


def control(svc, action, ask=False):
    """start | stop | restart through launchctl (sudo -n for system daemons).
    ask: without the one-time setup, let macOS ask for an administrator password."""
    t = target(svc)
    cmds = {"restart": [LAUNCHCTL, "kickstart", "-k", t],
            "stop": [LAUNCHCTL, "bootout", t],
            "start": [LAUNCHCTL, "bootstrap", t.rsplit("/", 1)[0], svc["plist"]]}
    if action not in cmds:
        raise ValueError("Unknown action")
    cmd = cmds[action]
    if svc["domain"] == "system" and os.geteuid() != 0:
        cmd = ["/usr/bin/sudo", "-n"] + cmd
    code, out = run(cmd, timeout=60)
    if code != 0 and cmd[0].endswith("sudo") and re.search(r"password is required|not allowed|not in the sudoers", out, re.I):
        from app.system import admin_prompt
        if not ask or not admin_prompt.available():
            raise PermissionError("Service control is not set up yet. Open Services on this Mac and press "
                                  f"Set up, or run once in Terminal: {setup_command()}")
        try:
            return admin_prompt.run(cmds[action], f"Mac Local AI OS wants to {action} {svc['name']}, a system service.")
        except admin_prompt.AdminError as exc:
            raise RuntimeError(str(exc)) from None
    if code != 0:
        raise RuntimeError(out[-400:] or f"launchctl exited with {code}")
    return out


async def watchdog(record, notify, audit):
    """Health-check every service; restart those with auto_restart after 3 failures."""
    async with httpx.AsyncClient(timeout=4, trust_env=False, follow_redirects=False) as client:
        svcs = discover()
        results = await asyncio.gather(*(health.check(s, client) for s in svcs.values()), return_exceptions=True)
        values = {}
        for svc, res in zip(svcs.values(), results):
            if not isinstance(res, dict):
                continue
            values[f"svc_{svc['id']}_up"] = 1.0 if res["ok"] else 0.0
            if res["ok"] or not svc["auto_restart"] or res["fails"] < 3:
                continue
            hist = [t for t in health.restarts.get(svc["id"], []) if time.time() - t < 3600]
            if hist and time.time() - hist[-1] < 300 or len(hist) >= 3:
                continue  # back off: at most every 5 min and 3 times an hour
            hist.append(time.time())
            health.restarts[svc["id"]] = hist
            try:
                await asyncio.to_thread(control, svc, "restart")
                audit("service.auto_restart", {"service": svc["id"], "reason": res["detail"]})
                notify(f"{svc['name']} restarted automatically", f"Health check failed {res['fails']} times ({res['detail']}).", "warning")
            except Exception as exc:  # noqa: BLE001
                notify(f"Could not restart {svc['name']}", str(exc)[:300], "critical")
        if values:
            record(values)
        return values


# ---- 169H: logs ------------------------------------------------------------------

def log_sources():
    out = []
    for svc in discover().values():
        for p in svc["logs"]:
            out.append({"id": f"{svc['id']}:{Path(p).name}", "name": f"{svc['name']} · {Path(p).name}",
                        "path": p, "kind": "service"})
    for fid, name, path in (("audit", "Audit log", DATA_DIR / "audit.jsonl"),
                            ("model-operations", "Model operations", DATA_DIR / "model-operations.jsonl")):
        out.append({"id": fid, "name": name, "path": str(path), "kind": "app"})
    # The app's own log: where the background service writes it, else where a
    # Terminal run writes it. Not listed twice when the service already shows it.
    from app.system import launchagent
    candidates = [os.environ.get("LOCAL_AI_LOG_FILE"), str(launchagent.LOG_DIR / "backend.log"),
                  str(BASE_DIR / "data" / "logs" / "backend.log")]
    candidates = [c for c in candidates if c]
    backend_log = next((c for c in candidates if Path(c).is_file() and Path(c).stat().st_size), candidates[0])
    if backend_log not in {s["path"] for s in out}:
        out.append({"id": "backend", "name": "Mac Local AI OS · backend log", "path": backend_log, "kind": "app"})
    for s in out:
        try:
            st = Path(s["path"]).stat()
            s["size_bytes"], s["modified"] = st.st_size, st.st_mtime
        except OSError:
            s["size_bytes"], s["modified"] = None, None
    return out


LEVEL_RE = re.compile(r"\b(ERROR|CRITICAL|FATAL|Traceback|WARN(?:ING)?|INFO|DEBUG)\b", re.I)


def level_of(line):
    m = LEVEL_RE.search(line)
    if not m:
        return "info"
    w = m.group(1).lower()
    return "error" if w in ("error", "critical", "fatal", "traceback") else "warning" if w.startswith("warn") else w


# Successful page/asset/poll requests (browser tabs ask /_app/version.json every
# minute, health checks...). Hidden by default so real events stand out.
ROUTINE_RE = re.compile(r'"(?:GET|HEAD|OPTIONS) [^"]*" (?:[23]\d\d)\b')


def tail(source_id, lines=500, query="", level="", routine=False):
    src = next((s for s in log_sources() if s["id"] == source_id), None)
    if not src:
        raise KeyError(source_id)
    path = Path(src["path"])
    try:
        size = path.stat().st_size
        with open(path, "rb") as fh:
            fh.seek(max(0, size - 4 * 1024 * 1024))
            data = fh.read().decode("utf-8", "replace")
    except OSError as exc:
        return {"source": src, "lines": [], "error": f"Cannot read: {exc.strerror or exc}"}
    rows = data.splitlines()
    if size > 4 * 1024 * 1024 and rows:
        rows = rows[1:]  # first line may be cut
    q = query.lower()
    out = []
    hidden = 0
    for line in reversed(rows):
        if q and q not in line.lower():
            continue
        if not routine and ROUTINE_RE.search(line):
            hidden += 1
            continue
        lv = level_of(line)
        if level and lv != level:
            continue
        out.append({"text": line[:4000], "level": lv})
        if len(out) >= lines:
            break
    out.reverse()
    return {"source": src, "lines": out, "error": None, "hidden_routine": hidden}


SETUP_SCRIPT = BASE_DIR / "scripts" / "install-service-control.sh"


def setup_command():
    return f'sudo "{SETUP_SCRIPT}"'


def sudoers_rule(user=None):
    user = user or os.environ.get("USER") or "user"
    cmds = []
    for svc in discover().values():
        if svc["domain"] != "system":
            continue
        t = f"system/{svc['label']}"
        cmds += [f"{LAUNCHCTL} kickstart -k {t}", f"{LAUNCHCTL} bootout {t}",
                 f"{LAUNCHCTL} bootstrap system {svc['plist']}"]
    return f"{user} ALL=(root) NOPASSWD: " + ", ".join(cmds) if cmds else ""


def is_local_url(url):
    host = (urlparse(url).hostname or "").lower()
    return host in ("127.0.0.1", "localhost", "::1") or host.endswith(".local") or re.match(
        r"^(10|192\.168|172\.(1[6-9]|2\d|3[01]))\.", host) is not None
