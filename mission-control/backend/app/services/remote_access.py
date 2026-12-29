"""Remote access: reach Mac Local AI OS from other places without opening ports.

Three ways, picked on the Settings page:
- "dashx"     DashX Private Access (recommended). The DashX agent on this Mac
              keeps an outbound tunnel; the app is published as a web app with
              SSO + MFA in the DashX console. The backend stays on 127.0.0.1.
- "tailscale" Tailscale Serve in front of 127.0.0.1:8090.
- "lan"       Only devices in the local network (HTTPS listener, see lan.py).

Security: a tunnel connector or reverse proxy talks to the backend from
127.0.0.1, so without care every remote visitor would look like the Mac
itself (automatic admin). The LanGuard middleware calls `classify()` for
loopback requests: anything that carries proxy headers or a host name that is
not a loopback name is treated as a remote request. Remote requests are
allowed only when the mode is dashx or tailscale, and they need a password
login like LAN requests. Headers can only lower trust, never raise it.

Settings live in CONFIG_DIR/mission-control.json under "remote".
"""
import ipaddress
import logging
import json
import os
import re
import shutil
import subprocess
import time
import urllib.request
from http.cookies import SimpleCookie
from pathlib import Path

from fastapi import Request

MODES = ("dashx", "tailscale", "lan")
MARKER = "x-laios-remote"
# Set by LanGuard (local dict only) when the request came from the saved DashX connector.
VIA_CONNECTOR = "x-laios-via-connector"
LOOPBACK_NAMES = {"127.0.0.1", "localhost", "::1", "[::1]"}
PROXY_HEADERS = ("x-forwarded-for", "x-forwarded-host", "forwarded", "x-real-ip")
SUFFIXES = {"dashx": ".dashxtech.com", "tailscale": ".ts.net", "lan": "\x00"}
HOST_RE = re.compile(r"[a-z0-9.-]{1,253}")

DASHX_STATUS_URL = os.environ.get("LOCAL_AI_DASHX_STATUS_URL", "http://127.0.0.1:7865/status")
DASHX_BINARY = Path("/usr/local/dashx/dashx-agent")
DASHX_DAEMON = Path("/Library/LaunchDaemons/com.dashx.agent.plist")
DASHX_LABEL = "com.dashx.agent"
DASHX_CONNECT_APP = Path("/Applications/DashX Connect.app")
TAILSCALE_PATHS = ("/Applications/Tailscale.app/Contents/MacOS/Tailscale",
                   "/opt/homebrew/bin/tailscale", "/usr/local/bin/tailscale")

# Last remote visit seen by the guard (in memory; shown on the card).
SEEN = {"host": None, "at": None, "blocked": 0, "untrusted_proxy": None}
# Tests replace these.
RUN = subprocess.run
FETCH = None

log = logging.getLogger(__name__)


# ---- settings ---------------------------------------------------------------

def settings():
    from app.services import lan
    raw = lan.read_settings().get("remote") or {}
    mode = raw.get("mode") if raw.get("mode") in MODES else "dashx"
    region = raw.get("region") if raw.get("region") in ("eu", "us") else "eu"
    hosts = [h for h in raw.get("hosts") or [] if isinstance(h, str) and HOST_RE.fullmatch(h)]
    app_url = raw.get("app_url") if isinstance(raw.get("app_url"), str) else ""
    return {"mode": mode, "region": region, "hosts": hosts, "app_url": app_url,
            "always_login": raw.get("always_login") is True,
            "connector_ips": [ip for ip in raw.get("connector_ips") or [] if _valid_ip(ip)][:5],
            "connector_only": raw.get("connector_only") is True}


def _valid_ip(value):
    try:
        ip = ipaddress.ip_address(value)
    except (TypeError, ValueError):
        return False
    return not ip.is_loopback and not ip.is_unspecified and not ip.is_multicast


def plain_ip(client):
    """'::ffff:192.168.7.52' (IPv4 seen through an IPv6 socket) -> '192.168.7.52'."""
    c = (client or "").strip().strip("[]")
    if c.lower().startswith("::ffff:") and "." in c:
        c = c[7:]
    return c.split("%")[0]


def lan_blocked(client):
    """With a connector on another device and "LAN only from the connector" on, other
    devices in the network are refused."""
    s = settings()
    return s["connector_only"] and bool(s["connector_ips"]) and plain_ip(client) not in s["connector_ips"]


def access_choice():
    """The one setting people pick: who can open the app from another device.
    "both" tunnel + local network, "tunnel" only DashX/Tailscale, "lan" only the
    local network, "none" only this Mac."""
    from app.services import lan
    s = settings()
    open_lan = lan.settings()["enabled"] and not (s["connector_only"] and s["connector_ips"])
    if s["mode"] == "lan":
        return "lan" if open_lan else "none"
    return "both" if open_lan else "tunnel"


def trusted_connector(client):
    """A DashX connector running on another device in the LAN, saved on the card.
    Only its X-Forwarded-* headers are believed; it still needs LAN access (HTTPS)."""
    return bool(client) and plain_ip(client) in settings()["connector_ips"]


def write_settings(remote):
    from app.services import lan
    data = lan.read_settings()
    data["remote"] = remote
    path = lan.SETTINGS_FILE
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        json.dump(data, f, indent=1)
    os.replace(tmp, path)


def tunnel_installed(mode):
    if mode == "dashx":
        return DASHX_BINARY.exists() or DASHX_DAEMON.exists()
    if mode == "tailscale":
        return any(Path(p).exists() for p in TAILSCALE_PATHS)
    return False


_STRICT = {"at": 0.0, "value": None}


def password_on_mac():
    """Whether the browser on this Mac must sign in with a password too.

    A tunnel such as DashX Private Access or Tailscale Serve connects to the app
    from 127.0.0.1 and may pass no X-Forwarded-* headers, so its visitors look
    exactly like someone sitting at this Mac. When such a tunnel is set up (or
    "always ask for a password" is on), the automatic local sign-in is switched
    off. Scripts keep working with the admin key. Only when an admin account
    exists, so nobody locks themselves out.
    Returns {"on": bool, "wanted": bool, "reason": str}."""
    now = time.monotonic()
    if _STRICT["value"] is not None and now - _STRICT["at"] < 5:
        return _STRICT["value"]
    from app.services import users
    s = settings()
    wanted, reason = False, ""
    if s["always_login"]:
        wanted, reason = True, "always ask for a password is on"
    elif s["mode"] in ("dashx", "tailscale") and tunnel_installed(s["mode"]):
        wanted, reason = True, ("the DashX agent" if s["mode"] == "dashx" else "Tailscale") + " is installed on this Mac"
    admins = any(u.get("role") == "admin" and not u.get("disabled") for u in users.load().values())
    value = {"on": wanted and admins, "wanted": wanted, "reason": reason}
    _STRICT.update(at=now, value=value)
    return value


def host_of_url(url):
    m = re.match(r"^https://([a-z0-9.-]{1,253})(?::\d+)?(/.*)?$", (url or "").strip().lower())
    return m.group(1) if m else None


# ---- request classification ---------------------------------------------------

def _bare_host(value):
    value = (value or "").strip().lower()
    if value.startswith("["):
        return value.split("]")[0] + "]"
    return value.rsplit(":", 1)[0] if value.count(":") == 1 else value


def is_proxied(headers):
    """True when a loopback request was forwarded by a tunnel or proxy."""
    if any(headers.get(h) for h in PROXY_HEADERS):
        return True
    host = _bare_host(headers.get("host", ""))
    return bool(host) and host not in LOOPBACK_NAMES


def public_host(headers):
    fwd = (headers.get("x-forwarded-host") or "").split(",")[0].strip()
    return _bare_host(fwd or headers.get("host", ""))


# Headers a trusted tunnel may use for the visitor's address, in order of preference.
CLIENT_IP_HEADERS = ("x-dashx-client-ip", "x-real-ip", "true-client-ip", "x-client-ip")
_logged_headers = set()


def _ip_or_none(raw):
    raw = (raw or "").strip().strip('"')
    if raw.startswith("[") and "]" in raw:
        raw = raw[1:raw.index("]")]
    elif raw.count(":") == 1:                      # 1.2.3.4:5678
        raw = raw.split(":")[0]
    try:
        ip = ipaddress.ip_address(raw)
    except ValueError:
        return None
    if ip.version == 6 and ip.ipv4_mapped:
        ip = ip.ipv4_mapped
    return None if ip.is_loopback else ip


def forwarded_ip(headers):
    """The visitor's address as the tunnel reports it (only trusted tunnels get here).
    X-Forwarded-For can be a chain (visitor, proxy1, ...): the first public address
    wins, else the first usable one."""
    found = []
    for item in (headers.get("x-forwarded-for") or "").split(","):
        found.append(_ip_or_none(item))
    for part in re.split(r"[,;]", headers.get("forwarded") or ""):
        k, _, v = part.strip().partition("=")
        if k.lower() == "for":
            found.append(_ip_or_none(v))
    for h in CLIENT_IP_HEADERS:
        found.append(_ip_or_none(headers.get(h)))
    found = [ip for ip in found if ip is not None]
    if not found:
        names = tuple(sorted(k for k in headers if k.startswith("x-") or k == "forwarded"))
        if names not in _logged_headers and len(_logged_headers) < 20:
            _logged_headers.add(names)
            log.warning("tunnel sent no visitor address; forwarding headers seen: %s", ", ".join(names) or "none")
        return "remote"
    public = next((ip for ip in found if ip.is_global), None)
    return str(public or found[0])


def display_host(headers):
    """Public name to show for a tunnel visit. A connector that forwards only the Mac's
    own LAN address (no X-Forwarded-Host) is shown as the saved DashX address."""
    host = public_host(headers)
    s = settings()
    saved = host_of_url(s["app_url"]) if s["app_url"] else None
    if saved and (host in LOOPBACK_NAMES or host in _mac_lan_hosts()):
        return saved
    return host


def as_remote(scope, headers):
    """New ASGI scope for a proxied request: remote client + marker header."""
    proto = (headers.get("x-forwarded-proto") or "").split(",")[0].strip().lower()
    scheme = scope.get("scheme", "http")
    if proto == "https":
        scheme = "wss" if scope["type"] == "websocket" else "https"
    new_headers = [(k, v) for k, v in scope.get("headers", []) if k.lower() != MARKER.encode()]
    new_headers.append((MARKER.encode(), b"1"))
    SEEN.update(host=display_host(headers), at=time.time())
    note_usage(headers)
    return {**scope, "client": (forwarded_ip(headers), 0), "scheme": scheme, "headers": new_headers}


# ---- DashX free plan traffic counter --------------------------------------------
# The DashX broker adds "X-DashX-Usage: used=<bytes>; limit=<bytes>; resets=<ISO UTC>"
# to every request for a free resource with a traffic limit (paid plans: no header).
# It strips any copy a visitor sends, so it is read only from a trusted tunnel in
# DashX mode. The app never asks DashX for it and needs no DashX API key.
USAGE_HEADER = "x-dashx-usage"
USAGE_WARN = 0.8
USAGE = {"value": None, "loaded": False, "saved_at": 0.0}
_USAGE_RE = re.compile(r"\s*(used|limit|resets)\s*=\s*([^;]+?)\s*(?:;|$)", re.I)


def _usage_path():
    from app.core.config import DATA_DIR
    return Path(DATA_DIR) / "dashx-usage.json"


def parse_usage(raw):
    """'used=2254857830; limit=5368709120; resets=2027-01-01T00:00:00Z' -> dict or None."""
    from datetime import datetime, timezone
    if not raw or len(raw) > 300:
        return None
    parts = {k.lower(): v for k, v in _USAGE_RE.findall(raw)}
    try:
        used, limit = int(parts["used"]), int(parts["limit"])
        resets = datetime.fromisoformat(parts["resets"].strip().replace("Z", "+00:00"))
    except (KeyError, ValueError):
        return None
    if used < 0 or limit <= 0 or limit > 1 << 60 or used > 1 << 60:
        return None
    if resets.tzinfo is None:
        resets = resets.replace(tzinfo=timezone.utc)
    resets = resets.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    return {"used": used, "limit": limit, "resets": resets}


def _save_usage(force=False):
    now = time.time()
    if not force and now - USAGE["saved_at"] < 300:
        return
    USAGE["saved_at"] = now
    try:
        path = _usage_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(USAGE["value"]))
        os.replace(tmp, path)
    except OSError as exc:
        log.debug("could not save DashX usage: %s", exc)


def _load_usage():
    if USAGE["loaded"]:
        return
    USAGE["loaded"] = True
    try:
        value = json.loads(_usage_path().read_text())
    except (OSError, ValueError):
        return
    if isinstance(value, dict) and value.get("used") is not None:
        USAGE["value"] = value


def note_usage(headers):
    """Remember the latest counter from a trusted DashX request (no header = no limit)."""
    if settings()["mode"] != "dashx":
        return
    _load_usage()
    old = USAGE["value"]
    raw = headers.get(USAGE_HEADER)
    if raw is None:
        if old is not None:
            USAGE["value"] = None
            _save_usage(force=True)
        return
    value = parse_usage(raw)
    if value is None:
        return
    value["at"] = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    USAGE["value"] = value
    changed = not old or old.get("limit") != value["limit"] or old.get("resets") != value["resets"]
    _save_usage(force=changed)


def usage():
    """Counter for the Settings card, or None (no free plan limit / reset date passed)."""
    from datetime import datetime, timezone
    _load_usage()
    value = USAGE["value"]
    if not value or settings()["mode"] != "dashx":
        return None
    try:
        resets = datetime.fromisoformat(value["resets"].replace("Z", "+00:00"))
        used, limit = int(value["used"]), int(value["limit"])
    except (KeyError, TypeError, ValueError):
        return None
    if resets <= datetime.now(timezone.utc):
        return None
    share = used / limit
    return {"used": used, "limit": limit, "resets": value["resets"], "at": value.get("at"),
            "share": round(share, 4), "warn": share >= USAGE_WARN, "over": used >= limit}


def strip_marker(scope):
    """Nobody may send the internal marker headers themselves."""
    raw = scope.get("headers", [])
    internal = (MARKER.encode(), VIA_CONNECTOR.encode())
    if any(k.lower() in internal for k, _ in raw):
        return {**scope, "headers": [(k, v) for k, v in raw if k.lower() not in internal]}
    return scope


def mark_connector(scope):
    """Scope of a request that came from the saved DashX connector (after as_remote)."""
    return {**scope, "headers": list(scope.get("headers", [])) + [(VIA_CONNECTOR.encode(), b"1")]}


_DETECTED = {"at": 0.0, "hosts": []}


def _mac_lan_hosts():
    """This Mac's own LAN names/IPs: the saved LAN hosts plus the detected ones
    (cached for a minute), so nobody has to type them in by hand."""
    from app.services import lan
    hosts = list(lan.settings()["hosts"])
    if time.time() - _DETECTED["at"] > 60:
        try:
            _DETECTED["hosts"] = lan.detect_hosts()
        except Exception:  # noqa: BLE001
            _DETECTED["hosts"] = []
        _DETECTED["at"] = time.time()
    hosts += _DETECTED["hosts"]
    return {_bare_host(h) for h in hosts if isinstance(h, str) and h}


def remote_principal(headers, check_origin=True, websocket=False):
    """For a proxied request: (principal or None, error or None)."""
    s = settings()
    if s["mode"] == "lan":
        SEEN["blocked"] += 1
        log.warning("remote access refused: remote access is set to LAN only")
        return None, (403, "Remote access is turned off (Settings > Network access)")
    host = public_host(headers)
    allowed = set(s["hosts"])
    if s["app_url"] and host_of_url(s["app_url"]):
        allowed.add(host_of_url(s["app_url"]))
    via_connector = headers.get(VIA_CONNECTOR) == "1"
    mac_hosts = set()
    if via_connector:
        # A connector on another device forwards to the Mac's own LAN address
        # (https://<Mac LAN IP>:8443) and may pass that on as the host. It is a
        # saved, trusted device and the password login is still required.
        mac_hosts = _mac_lan_hosts()
        allowed |= mac_hosts
    # Without a saved address only the tunnel's own domains are accepted, so a
    # DNS-rebinding page (evil.example -> 127.0.0.1) is refused.
    if host not in allowed and not host.endswith(SUFFIXES[s["mode"]]):
        SEEN["blocked"] += 1
        log.warning("remote access refused: unknown address %r (saved: %s)", host, sorted(allowed))
        return None, (403, f"Unknown address {host or '(none)'}: save it in Settings > Network access on the Mac")
    origin = headers.get("origin")
    # DashX rewrites Origin on WebSocket to the internal address (http://127.0.0.1:8090,
    # or https://<Mac LAN IP>:8443 with a connector on another device), which is also
    # the Host it sends; the public address is only in X-Forwarded-Host.
    # HTTP: Origin is the public address (https:// + X-Forwarded-Host). WebSocket:
    # DashX rewrites Origin to the internal address, which is also the Host it sends
    # (https://<Mac LAN IP>:8443, or http://127.0.0.1:<port> on the same Mac).
    ok = {f"https://{host}"}
    inside = (headers.get("host") or "").lower()
    if via_connector:
        if s["app_url"] and host_of_url(s["app_url"]):
            ok.add(f"https://{host_of_url(s['app_url'])}")
        if inside and _bare_host(inside) in mac_hosts:
            ok.add(f"https://{inside}")
        ok |= {f"https://{h}" for h in mac_hosts}
    if websocket and inside:
        ok |= {f"https://{inside}", f"http://{inside}"}
    if check_origin and origin and origin.rstrip("/").lower() not in ok:
        log.warning("remote access refused: origin %r for address %r", origin, host)
        return None, (403, "Invalid origin")
    from app.services.users import USER_COOKIE, principal_from_cookie
    cookie = SimpleCookie()
    try:
        cookie.load(headers.get("cookie", ""))
    except Exception:  # noqa: BLE001
        pass
    morsel = cookie.get(USER_COOKIE)
    return principal_from_cookie(morsel.value if morsel else None), None


# ---- detection ------------------------------------------------------------------

def _run(args, timeout=5):
    try:
        r = RUN(args, capture_output=True, text=True, timeout=timeout)
        return r.returncode, r.stdout
    except (OSError, subprocess.SubprocessError):
        return None, ""


def _fetch_json(url, timeout=2):
    if FETCH is not None:
        return FETCH(url)
    req = urllib.request.Request(url, headers={"Accept": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as r:  # noqa: S310 (loopback only)
        return json.loads(r.read(65536).decode() or "{}")


def dashx_status():
    """DashX agent: installed / running / connected, from its local status page."""
    out = {"installed": DASHX_BINARY.exists() or DASHX_DAEMON.exists(),
           "running": False, "connected": None, "version": None, "server": None,
           "hostname": None, "since": None, "connect_app": DASHX_CONNECT_APP.exists()}
    try:
        data = _fetch_json(DASHX_STATUS_URL)
    except Exception:  # noqa: BLE001
        data = None
    if isinstance(data, dict):
        # Only the fields we show; the agent's own log lines are never passed on.
        out.update(installed=True, running=True, connected=bool(data.get("connected")),
                   version=str(data.get("version") or "")[:40] or None,
                   server=str(data.get("server_url") or "")[:120] or None,
                   hostname=str(data.get("hostname") or "")[:120] or None,
                   since=str(data.get("started_at") or "")[:40] or None)
    elif out["installed"]:
        code, _ = _run(["launchctl", "print", f"system/{DASHX_LABEL}"])
        out["running"] = code == 0
    return out


def tailscale_status():
    binary = shutil.which("tailscale") or next((p for p in TAILSCALE_PATHS if Path(p).exists()), None)
    out = {"installed": bool(binary), "running": False, "name": None}
    if not binary:
        return out
    code, text = _run([binary, "status", "--json"])
    try:
        data = json.loads(text) if code == 0 else {}
    except ValueError:
        data = {}
    out["running"] = data.get("BackendState") == "Running"
    name = ((data.get("Self") or {}).get("DNSName") or "").rstrip(".")
    out["name"] = name or None
    return out


def backend_local_only():
    """The main listener is always 127.0.0.1; only the LAN listener opens a port."""
    from app.services import lan
    return not lan.settings()["enabled"]


def _node_count():
    from app.monitoring import nodes
    return len(nodes.load()["nodes"])


def overview():
    from app.services import lan, users
    s = settings()
    admins = sum(1 for u in users.load().values() if u["role"] == "admin" and not u.get("disabled"))
    return {
        **s,
        "choice": access_choice(),
        "nodes": _node_count(),
        "dashx": dashx_status(),
        "tailscale": tailscale_status(),
        "lan": {"enabled": lan.settings()["enabled"], "port": lan.settings()["port"], "hosts": lan.settings()["hosts"],
                "listening": lan.LISTENING["port"], "error": lan.LISTENING["error"]},
        "local_only": backend_local_only(),
        "admins": admins,
        "password_on_mac": password_on_mac(),
        "seen": {**SEEN, "at": SEEN["at"] and time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime(SEEN["at"]))},
        "local_port": 8090,
        "usage": usage(),
    }


# ---- API ---------------------------------------------------------------------------

from fastapi import APIRouter, Depends, HTTPException  # noqa: E402
from pydantic import BaseModel, ConfigDict, Field  # noqa: E402

router = APIRouter(prefix="/api/v1/security/remote-access", tags=["remote-access"])


def _authorize(request: Request):
    from app.services.model_operations import authorize
    return authorize(request)


def _local_admin(request: Request):
    from app.services.model_operations import check_local
    check_local(request)
    return _authorize(request)


class RemoteSettings(BaseModel):
    model_config = ConfigDict(extra="forbid")
    mode: str = Field(pattern="^(dashx|tailscale|lan)$")
    region: str = Field(default="eu", pattern="^(eu|us)$")
    app_url: str = Field(default="", max_length=300)
    hosts: list[str] = Field(default_factory=list, max_length=20)
    always_login: bool = False
    connector_ips: list[str] = Field(default_factory=list, max_length=5)
    connector_only: bool = False


@router.get("", dependencies=[Depends(_authorize)])
async def get_remote():
    import asyncio
    return await asyncio.to_thread(overview)


@router.put("", dependencies=[Depends(_local_admin)])
async def put_remote(body: RemoteSettings):
    import asyncio
    from app.services import audit_log
    app_url = body.app_url.strip()
    if app_url and not host_of_url(app_url):
        raise HTTPException(422, "The app address must start with https://")
    hosts = []
    for h in body.hosts:
        h = h.strip().lower()
        if h and not HOST_RE.fullmatch(h):
            raise HTTPException(422, f"Invalid host name: {h}")
        if h:
            hosts.append(h)
    ips = []
    for ip in body.connector_ips:
        ip = ip.strip()
        if ip and not _valid_ip(ip):
            raise HTTPException(422, f"Not a device address in your network: {ip}")
        if ip:
            ips.append(str(ipaddress.ip_address(ip)))
    remote = {"mode": body.mode, "region": body.region, "app_url": app_url, "hosts": hosts,
              "always_login": body.always_login, "connector_ips": ips,
              "connector_only": body.connector_only and bool(ips)}
    from app.services import lan
    current = settings()
    if current["connector_only"] and current["connector_ips"] and not ips:
        # The network was open to the connector only: without one it closes, it never opens to everybody.
        cfg = lan.settings()
        await lan.put_lan(lan.LanSettings(enabled=False, port=cfg["port"], hosts=cfg["hosts"]))
    write_settings(remote)
    _STRICT["value"] = None
    audit_log.record("remote_access.update", remote)
    return await asyncio.to_thread(overview)


class AccessChoice(BaseModel):
    model_config = ConfigDict(extra="forbid")
    choice: str = Field(pattern="^(both|tunnel|lan|none)$")
    tunnel: str | None = Field(default=None, pattern="^(dashx|tailscale)$")


@router.put("/choice", dependencies=[Depends(_local_admin)])
async def put_choice(body: AccessChoice):
    """One choice sets the tunnel, the local network listener and "connector only" together."""
    import asyncio
    from app.services import audit_log, lan
    s, cfg = settings(), lan.settings()
    tunnel = body.tunnel or (s["mode"] if s["mode"] != "lan" else "dashx")
    mode = tunnel if body.choice in ("both", "tunnel") else "lan"
    # A connector on another device comes in through the local network listener.
    connector_only = body.choice == "tunnel" and mode == "dashx" and bool(s["connector_ips"])
    listen = body.choice in ("both", "lan") or connector_only
    raw = {k: s[k] for k in ("region", "app_url", "hosts", "always_login", "connector_ips")}
    remote = {**raw, "mode": mode, "connector_only": connector_only}
    lan_body = lan.LanSettings(enabled=listen, port=cfg["port"], hosts=cfg["hosts"])
    # Whatever narrows access goes first, so nothing is open for a moment in between.
    if not listen:
        if cfg["enabled"]:
            await lan.put_lan(lan_body)
        write_settings(remote)
    elif connector_only:
        write_settings(remote)
        if not cfg["enabled"]:
            await lan.put_lan(lan_body)
    else:
        if not cfg["enabled"]:
            await lan.put_lan(lan_body)   # refuses when there is no admin password yet
        write_settings(remote)
    _STRICT["value"] = None
    audit_log.record("remote_access.update", {**remote, "choice": body.choice})
    return await asyncio.to_thread(overview)


# ---- sign-in log -----------------------------------------------------------------

signins = APIRouter(prefix="/api/v1/security/sign-ins", tags=["remote-access"],
                    dependencies=[Depends(_authorize)])


@signins.get("")
async def list_signins(request: Request):
    from app.services import sessions
    out = sessions.overview()
    me = (getattr(request.state, "principal", None) or {}).get("sid")
    for row in out["active"]:
        row["current"] = bool(me) and row["id"] == me
    return out


@signins.post("/{sid}/end")
async def end_signin(sid: str, request: Request):
    from app.services import audit_log, sessions
    ended = sessions.end(sid, "ended by an admin")
    if ended is None:
        raise HTTPException(404, "No active session with this id")
    by = (getattr(request.state, "principal", None) or {}).get("user", "admin")
    audit_log.record("session.end", {"user": ended["user"], "session": sid, "reason": "ended by an admin",
                                     "by": by, "via": ended.get("via"), "ip": ended.get("ip")})
    return sessions.overview()


class UnlockBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    user: str = Field(min_length=1, max_length=64)


@signins.post("/unlock")
async def unlock_account(body: UnlockBody, request: Request):
    from app.services import audit_log, sessions
    n = sessions.unlock(body.user.strip().lower())
    by = (getattr(request.state, "principal", None) or {}).get("user", "admin")
    audit_log.record("login.unlock", {"user": body.user[:64], "by": by, "cleared": n})
    return sessions.overview()
