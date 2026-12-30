"""164B/164E: connection manager and provider health checks.

A connection is an extra AI provider next to Splash and the CLIs:
Ollama, LM Studio, OpenAI, Anthropic or any OpenAI compatible server.
Stored in data/connections.json. API keys are referenced by name from
the API Vault (secret_ref), never stored here.

In the gateway every connection is provider "conn:<id>".
"""
import ipaddress
import json
import os
import re
from datetime import datetime, timezone
from urllib.parse import urlparse

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field

from app.core.config import DATA_DIR
from app.providers.http_api import ADAPTERS, AGENT_GATEWAYS, DEFAULT_URLS
from app.services import audit_log
from app.services.model_operations import authorize

router = APIRouter(
    prefix="/api/v1/connections",
    tags=["connections"],
    dependencies=[Depends(authorize)],
)

CONNECTIONS_FILE = DATA_DIR / "connections.json"
ID_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,39}$")


def now():
    return datetime.now(timezone.utc).isoformat()


def load():
    try:
        data = json.loads(CONNECTIONS_FILE.read_text())
        return data if isinstance(data, list) else []
    except (OSError, ValueError):
        return []


def save(items):
    CONNECTIONS_FILE.parent.mkdir(parents=True, exist_ok=True)
    tmp = CONNECTIONS_FILE.with_suffix(".tmp")
    tmp.write_text(json.dumps(items, indent=1))
    os.chmod(tmp, 0o600)
    os.replace(tmp, CONNECTIONS_FILE)


def is_local_url(url):
    """Loopback or private LAN address -> data stays on own hardware."""
    host = urlparse(url).hostname or ""
    if host in ("localhost",) or host.endswith(".local"):
        return True
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        return False
    return ip.is_loopback or ip.is_private or ip.is_link_local


def slug(text):
    s = re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")
    return (s or "connection")[:40]


def connections_using(secret_name):
    return [c["name"] for c in load() if c.get("secret_ref") == secret_name]


def find(conn_id):
    for c in load():
        if c["id"] == conn_id:
            return c
    return None


def provider_for(conn):
    from app.services import vault
    secret = vault.get_secret(conn["secret_ref"]) if conn.get("secret_ref") else None
    return ADAPTERS[conn["type"]](conn, secret)


def node_connections():
    """169L: remote nodes with an inference endpoint act as local connections."""
    try:
        from app.monitoring import nodes
        return nodes.connections()
    except Exception:  # noqa: BLE001
        return []


def get_provider(provider_id, model=None):
    """provider_id 'conn:<id>' -> adapter instance or None."""
    if not provider_id.startswith("conn:"):
        return None
    cid = provider_id[5:]
    conn = find(cid)
    if conn is None and cid == "node-auto":
        from app.monitoring import nodes
        best = nodes.resolve_auto(model)
        conn = dict(best, id="node-auto", name="Nodes · " + best["name"].split("· ")[-1]) if best else None
    elif conn is None and cid.startswith("node-"):
        conn = next((c for c in node_connections() if c["id"] == cid), None)
    return provider_for(conn) if conn else None


def all_providers():
    return [provider_for(c) for c in load() + node_connections()]


class ConnectionBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=1, max_length=60)
    type: str = Field(pattern="^(" + "|".join(ADAPTERS) + ")$")
    base_url: str | None = Field(default=None, max_length=300)
    secret_ref: str | None = Field(default=None, max_length=64)
    # None = detect from the URL (loopback / LAN = local).
    local: bool | None = None
    enabled: bool = True
    models: list[str] = Field(default_factory=list, max_length=200)
    default_model: str | None = Field(default=None, max_length=200)
    notes: str = Field(default="", max_length=500)
    # type "cli": any AI command line tool (see providers/custom_cli.py)
    command: str | None = Field(default=None, max_length=200)
    args: list[str] = Field(default_factory=list, max_length=40)
    output: str = Field(default="plain", pattern="^(plain|json)$")
    json_field: str | None = Field(default=None, max_length=60)


def validate(body):
    if body.type in AGENT_GATEWAYS and not body.default_model:
        body.default_model = AGENT_GATEWAYS[body.type]
    if body.type == "cli":
        from app.providers.custom_cli import check
        problems = check(body.model_dump())
        if problems:
            raise HTTPException(422, "; ".join(problems))
        # a CLI talks to its own cloud service: always treated as cloud
        return "cli://" + body.command, False
    url = (body.base_url or DEFAULT_URLS.get(body.type) or "").strip()
    parsed = urlparse(url)
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        raise HTTPException(422, "base_url must be an http(s) URL")
    if parsed.username or parsed.password:
        raise HTTPException(422, "Put credentials in the API Vault, not the URL")
    on_lan = is_local_url(url)
    local = on_lan and body.type not in AGENT_GATEWAYS
    if body.local is not None:
        # A public host can never be declared local (privacy routing).
        if body.local and not on_lan:
            raise HTTPException(422, "Only loopback/LAN hosts can be local")
        local = body.local
    if parsed.scheme == "http" and not on_lan:
        raise HTTPException(422, "Cloud connections must use https")
    if body.secret_ref:
        from app.services import vault
        if body.secret_ref not in vault.load_meta():
            raise HTTPException(422, "Unknown API Vault secret")
    return url.rstrip("/"), local


def public(conn):
    return {**conn, "provider": "conn:" + conn["id"]}


@router.get("")
async def list_connections():
    from app.providers.custom_cli import TEMPLATES
    return {"connections": [public(c) for c in load()],
            "types": sorted(ADAPTERS), "default_urls": DEFAULT_URLS, "cli_templates": TEMPLATES}


def only_on_this_mac(body, request):
    """A command line tool runs programs on this Mac: add or change it only here."""
    if body.type == "cli" and request is not None and request.client is not None \
            and request.client.host not in ("127.0.0.1", "::1", "testclient"):
        raise HTTPException(403, "Command line tools can only be added on the Mac itself")


@router.post("", status_code=201)
async def create_connection(body: ConnectionBody, request: Request = None):
    only_on_this_mac(body, request)
    url, local = validate(body)
    items = load()
    base = slug(body.name)
    cid, n = base, 2
    while any(c["id"] == cid for c in items):
        cid, n = f"{base}-{n}", n + 1
    conn = {"id": cid, **body.model_dump(), "base_url": url, "local": local,
            "created_at": now(), "updated_at": now()}
    items.append(conn)
    save(items)
    audit_log.record("connection.create", {"id": cid, "type": body.type,
                                           "local": local, "host": urlparse(url).hostname})
    return public(conn)


@router.put("/{conn_id}")
async def update_connection(conn_id: str, body: ConnectionBody, request: Request = None):
    only_on_this_mac(body, request)
    items = load()
    for i, c in enumerate(items):
        if c["id"] == conn_id:
            url, local = validate(body)
            items[i] = {**c, **body.model_dump(), "base_url": url,
                        "local": local, "updated_at": now()}
            save(items)
            audit_log.record("connection.update", {
                "id": conn_id, "local": local, "enabled": body.enabled,
                "host": urlparse(url).hostname})
            return public(items[i])
    raise HTTPException(404, "Connection not found")


@router.delete("/{conn_id}", status_code=204)
async def delete_connection(conn_id: str):
    items = load()
    rest = [c for c in items if c["id"] != conn_id]
    if len(rest) == len(items):
        raise HTTPException(404, "Connection not found")
    save(rest)
    audit_log.record("connection.delete", {"id": conn_id})


@router.post("/{conn_id}/test")
async def test_connection(conn_id: str):
    conn = find(conn_id)
    if conn is None:
        raise HTTPException(404, "Connection not found")
    provider = provider_for(conn)
    if conn.get("secret_ref") and not provider.secret:
        return {"ok": False, "error": "API key missing in the vault"}
    return await provider.health()


# ---- Claude Code / Codex: your own CLI login (subscription), no API keys ----------

class CliPathBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    path: str = Field(default="", max_length=500)


class CliTerminalBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    action: str = Field(pattern="^(login|install)$")


def _cli(cli_id):
    from app.providers.cli import CLI_PROVIDERS
    p = CLI_PROVIDERS.get(cli_id)
    if p is None:
        raise HTTPException(404, "Unknown CLI")
    return p


@router.get("/cli")
async def cli_status():
    import asyncio

    from app.providers.cli import CLI_PROVIDERS
    return {"clis": await asyncio.gather(*(asyncio.to_thread(p.status) for p in CLI_PROVIDERS.values()))}


@router.put("/cli/{cli_id}")
async def set_cli_path(cli_id: str, body: CliPathBody, principal=Depends(authorize)):
    import asyncio

    from app.providers.cli import save_cli_path
    p = _cli(cli_id)
    if principal.get("role") != "admin":
        raise HTTPException(403, "Only an admin can change this")
    path = os.path.expanduser(body.path.strip())
    if path and not (os.path.isabs(path) and os.path.isfile(path) and os.access(path, os.X_OK)):
        raise HTTPException(422, "Not a program on this Mac. Give the full path, e.g. /opt/homebrew/bin/" + p.binary)
    save_cli_path(p.binary, path)
    audit_log.record("cli.path", {"cli": cli_id, "custom": bool(path)})
    return await asyncio.to_thread(p.status)


AGENTS_WARNING = ("Google's terms may not allow this. Your Antigravity account could be blocked. "
                  "Use at your own risk.")


class CliAgentsBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    allowed: bool
    # the page showed AGENTS_WARNING and the user confirmed it
    warning_accepted: bool = False


@router.put("/cli/antigravity/agents")
async def antigravity_agents(body: CliAgentsBody, principal=Depends(authorize)):
    """Let agents, workflows and automations use Antigravity. Off by default: Google's
    terms may not allow it, so it is the account holder's own choice."""
    import asyncio

    from app.providers import retired
    from app.providers.cli import allow_antigravity_for_agents
    if principal.get("role") != "admin":
        raise HTTPException(403, "Only an admin can change this")
    if body.allowed and not body.warning_accepted:
        raise HTTPException(422, AGENTS_WARNING)
    allow_antigravity_for_agents(body.allowed)
    audit_log.record("cli.antigravity_agents", {
        "allowed": body.allowed, "user": principal.get("name") or principal.get("user"),
        **({"warning_accepted": AGENTS_WARNING} if body.allowed else {})})
    moved = [] if body.allowed else retired.move_chat_only()
    return {"moved": moved, "status": await asyncio.to_thread(_cli("antigravity").status)}


@router.post("/cli/{cli_id}/test")
async def cli_test(cli_id: str, principal=Depends(authorize)):
    """One real, tiny answer through the CLI: the only sure sign that the
    sign-in works (files on disk can outlive an account that was cut off)."""
    import asyncio
    import time

    from app.providers.cli import CliError, record_run
    p = _cli(cli_id)
    if principal.get("role") != "admin":
        raise HTTPException(403, "Only an admin can run a test")
    if not await asyncio.to_thread(p.available):
        raise HTTPException(409, f"{p.name} is not installed")
    started = time.monotonic()
    text, error = "", None
    try:
        async with asyncio.timeout(120):
            async for line in p.stream([{"role": "user", "content": "Reply with the single word OK."}], None):
                if line.startswith("data: {"):
                    try:
                        for ch in json.loads(line[6:]).get("choices") or []:
                            text += (ch.get("delta") or {}).get("content") or ""
                    except ValueError:
                        pass
    except TimeoutError:
        error = "No answer within 120 seconds"
        record_run(p.id, False, error)
    except (CliError, OSError) as exc:
        error = str(exc)
    if error is None and not text.strip():
        error = f"{p.name} ran but gave no answer"
        record_run(p.id, False, error)
    audit_log.record("cli.test", {"cli": cli_id, "ok": error is None})
    if error is None:
        from app.providers import model_catalog
        if model_catalog.due(p.id):
            await model_catalog.refresh(p.id)
    status = await asyncio.to_thread(p.status)
    return {"ok": error is None, "reply": text.strip()[:200], "error": error,
            "seconds": round(time.monotonic() - started, 1), "status": status}


@router.post("/cli/{cli_id}/models")
async def cli_models(cli_id: str, principal=Depends(authorize)):
    """Check now which models this CLI offers (happens by itself every few hours)."""
    import asyncio

    from app.providers import model_catalog
    p = _cli(cli_id)
    if principal.get("role") != "admin":
        raise HTTPException(403, "Only an admin can update the model list")
    if not await asyncio.to_thread(p.path):
        raise HTTPException(409, f"{p.name} is not installed")
    ok = await model_catalog.refresh(p.id)
    return {"ok": ok, "error": model_catalog.info(p.id)["error"],
            "models": await p.models(), "status": await asyncio.to_thread(p.status)}


@router.post("/cli/{cli_id}/terminal")
async def cli_terminal(cli_id: str, body: CliTerminalBody, request: Request, principal=Depends(authorize)):
    """Opens Terminal on this Mac with the sign-in or install command running."""
    import asyncio
    import shlex

    from app.providers.cli import CliError, open_terminal
    from app.services import lan
    p = _cli(cli_id)
    if (request.client.host if request.client else "") not in lan.LOOPBACK or principal.get("role") != "admin":
        raise HTTPException(403, "Open this page on the Mac itself to sign in")
    if body.action == "login":
        exe = await asyncio.to_thread(p.path)
        if not exe:
            raise HTTPException(409, f"{p.name} is not installed yet")
        command = f"{shlex.quote(exe)} {p.login_cmd}".strip()
        start = await asyncio.to_thread(p.home_dir)
        if start:
            command = f"cd {shlex.quote(str(start))} && {command}"
    else:
        command = p.install_command()
    try:
        await asyncio.to_thread(open_terminal, command)
    except (CliError, OSError) as exc:
        raise HTTPException(502, str(exc)) from exc
    audit_log.record("cli.terminal", {"cli": cli_id, "action": body.action})
    return {"ok": True, "command": command}


@router.get("/health")
async def health_all():
    """164E: health of every provider (Splash, CLIs, connections)."""
    import asyncio
    import time

    from app.providers.cli import CLI_PROVIDERS
    from app.providers.splash import splash

    async def splash_health():
        started = time.monotonic()
        try:
            models = await splash.models()
            return {"ok": True, "models": len(models),
                    "latency_ms": round((time.monotonic() - started) * 1000)}
        except Exception:  # noqa: BLE001
            return {"ok": False, "error": "Splash not reachable"}

    async def conn_health(p):
        if not p.conn.get("enabled", True):
            return {"ok": False, "error": "disabled"}
        if p.conn.get("secret_ref") and not p.secret:
            return {"ok": False, "error": "API key missing in the vault"}
        return await p.health()

    providers = all_providers()
    results = await asyncio.gather(splash_health(),
                                   *(conn_health(p) for p in providers))
    out = [{"provider": "splash", "name": splash.name, "local": True,
            **results[0]}]
    for st in await asyncio.gather(*(asyncio.to_thread(p.status) for p in CLI_PROVIDERS.values())):
        ok = st["state"] == "ready"
        count = sum(m["id"] != "default" for m in await CLI_PROVIDERS[st["id"]].models())
        out.append({"provider": st["id"], "name": st["name"], "local": False, "ok": ok,
                    **({"models": count} if ok and count else {}),
                    **({"detail": st["message"]} if ok else {"error": st["message"]})})
    for p, r in zip(providers, results[1:]):
        out.append({"provider": p.id, "name": p.name, "local": p.local, **r})
    return {"providers": out}
