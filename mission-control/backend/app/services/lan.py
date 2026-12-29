"""164K: access from other devices in the LAN over HTTPS.

Off by default. When enabled (Security page, admin, on the Mac itself):
- `python -m app.serve` also listens on 0.0.0.0:<port> with TLS, using a
  certificate signed by a private Local AI OS CA (CONFIG_DIR/tls). Install
  ca.crt on your other devices to trust it.
- Requests that do not come from loopback must use HTTPS, a known host
  name (this Mac's .local name or LAN IP) and a logged in user (password).
- The built frontend (frontend/dist) is served by the backend itself.

Settings live in CONFIG_DIR/mission-control.json under "lan".
"""
import ipaddress
import json
import os
import re
from pathlib import Path
import shutil
import socket
import subprocess
import tempfile
from http.cookies import SimpleCookie

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import FileResponse
from pydantic import BaseModel, ConfigDict, Field

from app.core.config import CONFIG_DIR, SETTINGS_FILE

TLS_DIR = CONFIG_DIR / "tls"
# Set by app.serve when the HTTPS LAN listener was started in this process.
LISTENING = {"port": None, "error": None}
# Set by app.serve: coroutine that starts/stops the LAN listener to match settings.
APPLY = None
FRONTEND_DIST = Path(__file__).resolve().parents[3] / "frontend" / "dist"
LOOPBACK = {"127.0.0.1", "::1"}
PUBLIC_PATHS = {"/api/v1/auth/login", "/api/v1/auth/status",
                "/api/v1/auth/logout", "/api/v1/security/lan/ca.crt",
                # Node agents authenticate with an enrollment code or their own token.
                "/api/v1/node-agent/register", "/api/v1/node-agent/heartbeat",
                "/api/v1/node-agent/script", "/api/v1/node-agent/install"}


NODE_PATHS = {"/api/v1/node-agent/register", "/api/v1/node-agent/heartbeat",
              "/api/v1/node-agent/script", "/api/v1/node-agent/install"}


def node_channel(scope):
    """Nodes may use their own channel also when only the DashX connector may connect:
    reports of paired nodes always (they need the node's token), installing and pairing
    only while a code from Add node is valid."""
    path = scope.get("path", "")
    if scope["type"] != "http" or path not in NODE_PATHS:
        return False
    if path.endswith("/heartbeat"):
        return True
    from app.monitoring import nodes
    return nodes.pairing_open()


def read_settings():
    try:
        data = json.loads(SETTINGS_FILE.read_text())
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def settings():
    lan = read_settings().get("lan") or {}
    return {
        "enabled": bool(lan.get("enabled")),
        "port": int(lan.get("port") or 8443),
        "hosts": [h for h in lan.get("hosts") or [] if isinstance(h, str)],
    }


def write_settings(lan):
    data = read_settings()
    data["lan"] = lan
    SETTINGS_FILE.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    tmp = SETTINGS_FILE.with_suffix(".tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        json.dump(data, f, indent=1)
    os.replace(tmp, SETTINGS_FILE)


def detect_hosts():
    """This Mac's Bonjour name and private IPv4 addresses."""
    hosts = []
    try:
        name = subprocess.run(["scutil", "--get", "LocalHostName"],
                              capture_output=True, text=True, timeout=5)
        if name.returncode == 0 and name.stdout.strip():
            hosts.append(name.stdout.strip().lower() + ".local")
    except (OSError, subprocess.SubprocessError):
        pass
    if not hosts:
        hosts.append(socket.gethostname().split(".")[0].lower() + ".local")
    try:
        out = subprocess.run(["ifconfig"], capture_output=True, text=True,
                             timeout=5).stdout
    except (OSError, subprocess.SubprocessError):
        out = ""
    for ip in re.findall(r"\binet (\d+\.\d+\.\d+\.\d+)", out):
        addr = ipaddress.ip_address(ip)
        if addr.is_private and not addr.is_loopback and ip not in hosts:
            hosts.append(ip)
    return hosts


def cert_files():
    return TLS_DIR / "server.crt", TLS_DIR / "server.key", TLS_DIR / "ca.crt"


def has_certificate():
    return all(p.exists() for p in cert_files())


def generate_certificate(hosts):
    """Private CA (10 years) + server cert (825 days, Apple's limit)."""
    openssl = shutil.which("openssl") or "/usr/bin/openssl"
    TLS_DIR.mkdir(mode=0o700, parents=True, exist_ok=True)
    ca_key, ca_crt = TLS_DIR / "ca.key", TLS_DIR / "ca.crt"
    srv_key, srv_crt = TLS_DIR / "server.key", TLS_DIR / "server.crt"
    sans = ",".join(
        ("IP:" if re.fullmatch(r"[\d.]+", h) else "DNS:") + h
        for h in [*hosts, "localhost"]
    ) + ",IP:127.0.0.1"

    def run(*args):
        proc = subprocess.run([openssl, *args], capture_output=True,
                              text=True, timeout=60)
        if proc.returncode != 0:
            raise HTTPException(500, "openssl failed: " + proc.stderr[-300:])

    old_umask = os.umask(0o077)
    try:
        with tempfile.TemporaryDirectory() as tmp:
            ext = os.path.join(tmp, "ext.cnf")
            with open(ext, "w") as f:
                f.write(
                    "[v3_ca]\nbasicConstraints=critical,CA:TRUE\n"
                    "keyUsage=critical,keyCertSign,cRLSign\n"
                    "subjectKeyIdentifier=hash\n"
                    "[v3_srv]\nbasicConstraints=critical,CA:FALSE\n"
                    "keyUsage=critical,digitalSignature,keyEncipherment\n"
                    "extendedKeyUsage=serverAuth\n"
                    f"subjectAltName={sans}\n"
                )
            if not (ca_key.exists() and ca_crt.exists()):
                run("req", "-x509", "-newkey", "rsa:3072", "-nodes", "-sha256",
                    "-days", "3650", "-keyout", str(ca_key), "-out", str(ca_crt),
                    "-subj", "/CN=Local AI OS private CA",
                    "-extensions", "v3_ca", "-config", _req_config(tmp, ext))
            csr = os.path.join(tmp, "server.csr")
            run("req", "-newkey", "rsa:2048", "-nodes", "-sha256",
                "-keyout", str(srv_key), "-out", csr,
                "-subj", f"/CN={hosts[0] if hosts else 'localhost'}",
                "-config", _req_config(tmp, ext))
            run("x509", "-req", "-in", csr, "-CA", str(ca_crt),
                "-CAkey", str(ca_key), "-CAcreateserial",
                "-CAserial", os.path.join(tmp, "ca.srl"),
                "-days", "825", "-sha256", "-out", str(srv_crt),
                "-extfile", ext, "-extensions", "v3_srv")
    finally:
        os.umask(old_umask)
    for p in (ca_key, srv_key):
        os.chmod(p, 0o600)


def _req_config(tmp, ext):
    path = os.path.join(tmp, "req.cnf")
    if not os.path.exists(path):
        with open(path, "w") as f, open(ext) as e:
            f.write("[req]\ndistinguished_name=dn\n[dn]\n" + e.read())
    return path


# ---- request classification ------------------------------------------------

def host_ok(host_header, lan):
    host, sep, port = (host_header or "").rpartition(":")
    if not sep:
        host, port = host_header or "", ""
    port = port or "443"
    hosts = [h.lower() for h in lan["hosts"]]
    return bool(host) and host.lower() in hosts and port == str(lan["port"])


def lan_principal(headers, scheme, check_origin=True):
    """For a non-loopback request: (principal or None, error or None).
    check_origin=False for plain GETs of the page and its files: browsers send
    Origin with crossorigin scripts and styles, and those need no session."""
    from app.services import remote_access
    if headers.get(remote_access.MARKER) == "1":
        return remote_access.remote_principal(headers, check_origin=check_origin,
                                              websocket=scheme in ("ws", "wss"))
    lan = settings()
    if not lan["enabled"]:
        return None, (403, "Local access required")
    if scheme not in ("https", "wss"):
        return None, (403, "HTTPS required")
    host = headers.get("host", "")
    if not host_ok(host, lan):
        return None, (403, "Invalid host")
    origin = headers.get("origin")
    if check_origin and origin and origin != f"https://{host}":
        return None, (403, "Invalid origin")
    from app.services.users import USER_COOKIE, principal_from_cookie
    cookie = SimpleCookie()
    try:
        cookie.load(headers.get("cookie", ""))
    except Exception:  # noqa: BLE001
        pass
    morsel = cookie.get(USER_COOKIE)
    return principal_from_cookie(morsel.value if morsel else None), None


class LanGuard:
    """ASGI middleware: every non-loopback request (HTTP and WebSocket)
    needs LAN mode, HTTPS, a known host name and a logged in user."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] not in ("http", "websocket"):
            return await self.app(scope, receive, send)
        from app.services import remote_access
        scope = remote_access.strip_marker(scope)
        client = (scope.get("client") or ("", 0))[0]
        headers = {k.decode("latin-1").lower(): v.decode("latin-1")
                   for k, v in scope.get("headers", [])}
        if client in LOOPBACK:
            if not remote_access.is_proxied(headers):
                return await self.app(scope, receive, send)
            # A tunnel (DashX, Tailscale Serve) or proxy: treat as remote.
            scope = remote_access.as_remote(scope, headers)
            headers[remote_access.MARKER] = "1"
        elif remote_access.lan_blocked(client) and not node_channel(scope):
            remote_access.SEEN["blocked"] += 1
            error = (403, "Only the DashX connector may connect from the network (Settings > Network access)")
            return await _refuse(scope, send, *error)
        elif remote_access.is_proxied(headers) and remote_access.trusted_connector(client):
            # A DashX connector on another device in the LAN: same rules as a tunnel on this Mac.
            scope = remote_access.mark_connector(remote_access.as_remote(scope, headers))
            headers[remote_access.MARKER] = "1"
            headers[remote_access.VIA_CONNECTOR] = "1"

        path = scope.get("path", "")
        is_api = path.startswith(("/api/", "/ws/", "/docs", "/openapi"))
        static = scope["type"] == "http" and not is_api and scope.get("method") in ("GET", "HEAD")
        principal, error = lan_principal(headers, scope.get("scheme", "http"), check_origin=not static)
        # Automation webhooks carry their own secret in the address.
        hook = scope["type"] == "http" and path.startswith("/api/v1/automations/hook/")
        # The WhatsApp webhook is signed by Meta with the app secret (checked in whatsapp.py).
        hook = hook or (scope["type"] == "http" and path == "/api/v1/whatsapp/webhook")
        # Ollama-compatible paths of the API for other apps check their own API key.
        hook = hook or (scope["type"] == "http" and path in ("/api/tags", "/api/version", "/api/chat",
                                                             "/api/generate", "/api/show"))
        if error is None and (principal or path in PUBLIC_PATHS or not is_api or hook):
            return await self.app(scope, receive, send)

        if error and client not in LOOPBACK and remote_access.is_proxied(headers) \
                and not remote_access.trusted_connector(client):
            # X-Forwarded-* from a device that is not saved as the DashX connector: not believed.
            remote_access.SEEN["untrusted_proxy"] = client
            import logging
            logging.getLogger(__name__).warning("refused X-Forwarded-* from %r (saved connector IPs: %s)",
                                                client, remote_access.settings()["connector_ips"])
            error = (403, f"This visit came through a proxy at {client}. If that is your DashX connector, "
                          f"enter {client} in Settings > Network access on the Mac.")
        code, message = error or (401, "Login required")
        await _refuse(scope, send, code, message)


async def _refuse(scope, send, code, message):
    if scope["type"] == "websocket":
        await send({"type": "websocket.close", "code": 1008})
        return
    body = json.dumps({"detail": message}).encode()
    await send({"type": "http.response.start", "status": code,
                "headers": [(b"content-type", b"application/json")]})
    await send({"type": "http.response.body", "body": body})


# ---- admin API ---------------------------------------------------------------

def _authorize(request: Request):
    from app.services.model_operations import authorize
    return authorize(request)


def _local_admin(request: Request):
    from app.services.model_operations import check_local
    check_local(request)
    return _authorize(request)


router = APIRouter(prefix="/api/v1/security/lan", tags=["lan"])


class LanSettings(BaseModel):
    model_config = ConfigDict(extra="forbid")
    enabled: bool
    port: int = Field(default=8443, ge=1024, le=65535)
    hosts: list[str] = Field(default_factory=list, max_length=20)


@router.get("", dependencies=[Depends(_authorize)])
async def get_lan():
    from app.services import users
    return {**settings(), "certificate": has_certificate(),
            "detected_hosts": detect_hosts(),
            "users": len(users.load()),
            "admins": sum(1 for u in users.load().values()
                          if u["role"] == "admin" and not u.get("disabled")),
            "listening": LISTENING["port"],
            "listen_error": LISTENING["error"],
            "live_apply": APPLY is not None,
            "frontend_built": (FRONTEND_DIST / "index.html").is_file(),
            "note": "Changes apply immediately when started with scripts/run-backend.sh."}


@router.put("", dependencies=[Depends(_local_admin)])
async def put_lan(body: LanSettings):
    from app.services import audit_log, users
    hosts = [h.strip().lower() for h in body.hosts if h.strip()] or detect_hosts()
    for h in hosts:
        if not re.fullmatch(r"[a-z0-9.-]{1,253}", h):
            raise HTTPException(422, f"Invalid host name: {h}")
    if body.enabled:
        if not any(u["role"] == "admin" and not u.get("disabled")
                   for u in users.load().values()):
            raise HTTPException(409, "Create an admin user first (LAN needs a password login)")
        if not has_certificate():
            generate_certificate(hosts)
    lan = {"enabled": body.enabled, "port": body.port, "hosts": hosts}
    write_settings(lan)
    audit_log.record("lan.update", lan)
    await apply()
    return {**lan, "certificate": has_certificate(), "listening": LISTENING["port"],
            "listen_error": LISTENING["error"]}


async def apply():
    """Start/stop the LAN listener now (only when running under app.serve)."""
    if APPLY is not None:
        await APPLY()


@router.post("/certificate", dependencies=[Depends(_local_admin)])
async def renew_certificate():
    from app.services import audit_log
    lan = settings()
    hosts = lan["hosts"] or detect_hosts()
    generate_certificate(hosts)
    audit_log.record("lan.certificate", {"hosts": hosts})
    await apply()
    return {"certificate": True, "hosts": hosts}


@router.get("/ca.crt")
async def ca_certificate():
    ca = TLS_DIR / "ca.crt"
    if not ca.exists():
        raise HTTPException(404, "No certificate yet")
    return FileResponse(ca, media_type="application/x-x509-ca-cert",
                        filename="local-ai-os-ca.crt")
