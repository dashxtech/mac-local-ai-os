"""MCP servers: connect Model Context Protocol servers and let agents use their tools.

A server is either a local program (stdio: a command such as `npx -y
@modelcontextprotocol/server-filesystem ~/Notes`) or a remote endpoint
(Streamable HTTP). Each call opens a short session: initialize, then one
request, then close, so nothing keeps running in the background.

Secrets (a token for the server) live in the vault as "mcp-<id>": for stdio
servers they are passed in one environment variable, for HTTP servers as an
Authorization header. Agents reach servers only through the mcp_list and
mcp_call tools; mcp_call always waits for your OK unless you marked that
tool as safe on the Connections page.
"""
import asyncio
import ipaddress
import json
import os
import re
import shlex
import threading
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlparse

import httpx

from app.core.config import DATA_DIR

FILE = DATA_DIR / "mcp-servers.json"
PROTOCOL = "2025-06-18"
CLIENT = {"name": "mac-local-ai-os", "version": "1.0"}
ID_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,39}$")
ENV_RE = re.compile(r"^[A-Z_][A-Z0-9_]{0,63}$")
MAX_OUT = 16_000
http_transport = None   # tests inject an httpx.MockTransport
_lock = threading.Lock()


class McpError(Exception):
    pass


def now():
    return datetime.now(timezone.utc).isoformat()


# ---- registry -----------------------------------------------------------------------

def load():
    try:
        data = json.loads(FILE.read_text())
        return data if isinstance(data, list) else []
    except (OSError, ValueError):
        return []


def save(items):
    FILE.parent.mkdir(parents=True, exist_ok=True)
    tmp = FILE.with_suffix(".tmp")
    tmp.write_text(json.dumps(items, indent=1))
    os.chmod(tmp, 0o600)
    os.replace(tmp, FILE)


def get(sid):
    return next((s for s in load() if s["id"] == sid), None)


def secret_name(sid):
    return f"mcp-{sid}"


def update(sid, **fields):
    with _lock:
        items = load()
        for s in items:
            if s["id"] == sid:
                s.update(fields)
                save(items)
                return s
    return None


def add(server):
    with _lock:
        items = load()
        base = re.sub(r"[^a-z0-9]+", "-", server["name"].lower()).strip("-")[:30] or "server"
        sid, n = base, 2
        while any(s["id"] == sid for s in items):
            sid, n = f"{base}-{n}", n + 1
        item = {"id": sid, "enabled": True, "created_at": now(), "tools": [], "trusted": [],
                "last_check": None, "last_ok": None, "last_error": None, "server_info": None,
                "calls": 0, **server}
        items.append(item)
        save(items)
    return item


def remove(sid):
    with _lock:
        items = load()
        rest = [s for s in items if s["id"] != sid]
        save(rest)
        return len(rest) != len(items)


def find(ref):
    """A server by id or name (agents may use either)."""
    items = [s for s in load() if s.get("enabled", True)]
    ref = str(ref or "").strip().lower()
    for s in items:
        if s["id"] == ref or s["name"].lower() == ref:
            return s
    raise McpError(f"No MCP server called '{ref}'. Connected: "
                   + (", ".join(s["id"] for s in items) or "none"))


# ---- validation -----------------------------------------------------------------------

def private_host(host):
    if host in ("localhost",) or host.endswith(".local"):
        return True
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        return False
    return ip.is_private or ip.is_loopback or ip.is_link_local


def check(body):
    """Normalise and validate a server definition; raises McpError."""
    transport = body.get("transport")
    out = {"name": str(body.get("name") or "").strip()[:60], "transport": transport}
    if not out["name"]:
        raise McpError("Give the server a name")
    env = body.get("env") or {}
    if not isinstance(env, dict) or any(not ENV_RE.fullmatch(str(k)) for k in env):
        raise McpError("Environment variable names must look like MY_SETTING")
    secret_env = str(body.get("secret_env") or "").strip()
    if secret_env and not ENV_RE.fullmatch(secret_env):
        raise McpError("The token variable name must look like GITHUB_TOKEN")
    if transport == "stdio":
        command = str(body.get("command") or "").strip()
        if not command:
            raise McpError("Enter the command that starts the server, e.g. npx -y @modelcontextprotocol/server-memory")
        args = body.get("args")
        if args is None:
            try:
                parts = shlex.split(command)
            except ValueError as exc:
                raise McpError(f"Could not read the command: {exc}")
            command, args = parts[0], parts[1:]
        if not isinstance(args, list) or len(args) > 40:
            raise McpError("Too many arguments")
        out.update(command=command, args=[str(a)[:500] for a in args],
                   env={str(k): str(v)[:1000] for k, v in env.items()}, secret_env=secret_env)
    elif transport == "http":
        url = str(body.get("url") or "").strip()
        u = urlparse(url)
        if u.scheme not in ("https", "http") or not u.hostname:
            raise McpError("Enter the server URL, e.g. https://example.com/mcp")
        if u.scheme == "http" and not private_host(u.hostname):
            raise McpError("Plain http is only allowed on this Mac or your local network; use https")
        if u.username or u.password:
            raise McpError("Do not put a password in the URL; use the token field")
        out.update(url=url, header=str(body.get("header") or "Authorization").strip()[:60])
        if not re.fullmatch(r"[A-Za-z0-9-]{1,60}", out["header"]):
            raise McpError("Invalid header name")
    else:
        raise McpError("Transport must be stdio (a program on this Mac) or http (a URL)")
    return out


def secret_for(server):
    from app.services import vault
    try:
        return vault.get_secret(secret_name(server["id"]))
    except Exception:   # noqa: BLE001 - a missing secret just means no token
        return None


# ---- JSON-RPC sessions ---------------------------------------------------------------

def _request(rid, method, params=None):
    msg = {"jsonrpc": "2.0", "id": rid, "method": method}
    if params is not None:
        msg["params"] = params
    return msg


INIT = {"protocolVersion": PROTOCOL, "capabilities": {}, "clientInfo": CLIENT}


def _result(msg, method):
    if "error" in msg:
        err = msg["error"] or {}
        raise McpError(f"{method} failed: {err.get('message') if isinstance(err, dict) else err}")
    return msg.get("result") or {}


async def _stdio(server, method, params, timeout):
    from app.providers.cli import search_path
    env = {"PATH": search_path(), "HOME": str(Path.home()), "LANG": "en_US.UTF-8",
           "TMPDIR": os.environ.get("TMPDIR", "/tmp"), **(server.get("env") or {})}
    if server.get("secret_env"):
        token = secret_for(server)
        if token:
            env[server["secret_env"]] = token
    import shutil
    exe = shutil.which(server["command"], path=env["PATH"]) or server["command"]
    try:
        proc = await asyncio.create_subprocess_exec(
            exe, *server.get("args", []), env=env, cwd=str(Path.home()),
            stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE, limit=8 * 1024 * 1024)
    except OSError as exc:
        raise McpError(f"Could not start {server['command']}: {exc.strerror or exc}")
    err_task = asyncio.create_task(proc.stderr.read())

    async def send(msg):
        proc.stdin.write((json.dumps(msg) + "\n").encode())
        await proc.stdin.drain()

    async def wait_for(rid):
        while True:
            raw = await proc.stdout.readline()
            if not raw:
                err = (await err_task).decode(errors="replace").strip()
                raise McpError("The server stopped" + (f": {err[-300:]}" if err else ""))
            try:
                msg = json.loads(raw)
            except ValueError:
                continue          # log lines printed on stdout
            if not isinstance(msg, dict):
                continue
            if msg.get("id") == rid and ("result" in msg or "error" in msg):
                return msg
            if "method" in msg and "id" in msg:
                # the server asks us something (ping, roots, sampling): answer politely
                reply = {"jsonrpc": "2.0", "id": msg["id"]}
                if msg["method"] == "ping":
                    reply["result"] = {}
                elif msg["method"] == "roots/list":
                    reply["result"] = {"roots": []}
                else:
                    reply["error"] = {"code": -32601, "message": "Not supported by this client"}
                await send(reply)

    try:
        async with asyncio.timeout(timeout):
            await send(_request(1, "initialize", INIT))
            info = _result(await wait_for(1), "initialize")
            await send({"jsonrpc": "2.0", "method": "notifications/initialized"})
            if method is None:
                return info, None
            await send(_request(2, method, params))
            return info, _result(await wait_for(2), method)
    except TimeoutError:
        raise McpError(f"The server did not answer within {timeout} s")
    finally:
        if proc.returncode is None:
            try:
                proc.stdin.close()
                await asyncio.wait_for(proc.wait(), 2)
            except (TimeoutError, OSError, ConnectionError):
                proc.kill()
                await proc.wait()
        err_task.cancel()


def _sse_messages(text):
    for block in re.split(r"\r?\n\r?\n", text):
        data = "\n".join(line[5:].lstrip() for line in block.splitlines() if line.startswith("data:"))
        if data:
            try:
                yield json.loads(data)
            except ValueError:
                continue


async def _http(server, method, params, timeout):
    headers = {"Accept": "application/json, text/event-stream", "Content-Type": "application/json"}
    oauth = server.get("auth") == "oauth"
    if oauth:
        from app.integrations import mcp_oauth
        try:
            token = await mcp_oauth.access_token(server["id"])
        except mcp_oauth.OAuthError as exc:
            raise McpError(str(exc))
        if not token:
            raise McpError(f"Not signed in to {server['name']} yet. Open Marketplace > Apps and press Sign in.")
        headers["Authorization"] = f"Bearer {token}"
        token = None
    else:
        token = secret_for(server)
    if token:
        hdr = server.get("header") or "Authorization"
        headers[hdr] = f"Bearer {token}" if hdr.lower() == "authorization" and " " not in token else token

    async def post(client, msg, rid):
        r = await client.post(server["url"], json=msg, headers=headers)
        if r.status_code == 401 and oauth and not retried:
            raise _Expired()
        if r.status_code in (401, 403):
            raise McpError(("The sign-in was refused (HTTP %d). Sign in again in Marketplace > Apps." if oauth
                            else "The server refused the token (HTTP %d)") % r.status_code)
        if r.status_code == 404 and "Mcp-Session-Id" in headers:
            raise McpError("The server ended the session; try again")
        if r.status_code >= 400:
            raise McpError(f"HTTP {r.status_code}: {r.text[:200]}")
        if sid := r.headers.get("mcp-session-id"):
            headers["Mcp-Session-Id"] = sid
        if rid is None:
            return None
        ctype = r.headers.get("content-type", "")
        msgs = _sse_messages(r.text) if "event-stream" in ctype else [r.json()]
        for m in msgs:
            for one in (m if isinstance(m, list) else [m]):
                if isinstance(one, dict) and one.get("id") == rid:
                    return one
        raise McpError("The server sent no answer")

    retried = False
    for attempt in (1, 2):
        try:
            return await _http_once(server, method, params, timeout, headers, post)
        except _Expired:
            from app.integrations import mcp_oauth
            retried = True
            headers.pop("Mcp-Session-Id", None)
            try:
                headers["Authorization"] = "Bearer " + await mcp_oauth.access_token(server["id"], force_refresh=True)
            except (mcp_oauth.OAuthError, TypeError) as exc:
                raise McpError(str(exc) if isinstance(exc, mcp_oauth.OAuthError) else "Not signed in")
    raise McpError("The sign-in was refused. Sign in again in Marketplace > Apps.")


class _Expired(Exception):
    pass


async def _http_once(server, method, params, timeout, headers, post):
    try:
        async with httpx.AsyncClient(timeout=timeout, follow_redirects=False, transport=http_transport) as client:
            info = _result(await post(client, _request(1, "initialize", INIT), 1), "initialize")
            headers["MCP-Protocol-Version"] = str(info.get("protocolVersion") or PROTOCOL)
            await post(client, {"jsonrpc": "2.0", "method": "notifications/initialized"}, None)
            result = None
            if method is not None:
                result = _result(await post(client, _request(2, method, params), 2), method)
            if "Mcp-Session-Id" in headers:
                try:
                    await client.delete(server["url"], headers=headers)
                except httpx.HTTPError:
                    pass
            return info, result
    except httpx.TimeoutException:
        raise McpError(f"The server did not answer within {timeout} s")
    except httpx.HTTPError as exc:
        raise McpError(f"Could not reach the server ({type(exc).__name__})")
    except ValueError:
        raise McpError("The server sent something that is not JSON")


async def session(server, method=None, params=None, timeout=60):
    run = _stdio if server["transport"] == "stdio" else _http
    return await run(server, method, params, timeout)


# ---- what agents and the UI use --------------------------------------------------------

def _tool_row(t):
    ann = t.get("annotations") or {}
    return {"name": str(t.get("name"))[:120], "title": str(t.get("title") or ann.get("title") or "")[:120],
            "description": str(t.get("description") or "")[:600],
            "input_schema": t.get("inputSchema") or {},
            "read_only": bool(ann.get("readOnlyHint"))}


async def refresh(server):
    """Connect, read the tool list and remember it (also the server's health)."""
    try:
        info, result = await session(server, "tools/list", {}, timeout=60)
        tools = [_tool_row(t) for t in (result or {}).get("tools", []) if isinstance(t, dict) and t.get("name")]
        si = info.get("serverInfo") or {}
        extra = {}
        if server.get("trust_read_only"):
            # App Catalog "read-only tools run without asking": tools the server marks read-only
            known = {t["name"] for t in tools}
            extra["trusted"] = sorted((set(server.get("trusted") or []) & known)
                                      | {t["name"] for t in tools if t["read_only"]})
        update(server["id"], tools=tools, **extra, last_check=now(), last_ok=now(), last_error=None,
               server_info={"name": str(si.get("name") or "")[:80], "version": str(si.get("version") or "")[:40]})
        return {"ok": True, "tools": len(tools), "server": si.get("name")}
    except McpError as exc:
        update(server["id"], last_check=now(), last_error=str(exc)[:300])
        return {"ok": False, "error": str(exc)}


def format_result(result):
    parts = []
    for c in result.get("content") or []:
        if not isinstance(c, dict):
            continue
        if c.get("type") == "text":
            parts.append(str(c.get("text") or ""))
        elif c.get("type") == "resource":
            r = c.get("resource") or {}
            parts.append(str(r.get("text") or f"[resource {r.get('uri', '')}]"))
        elif c.get("type") == "resource_link":
            parts.append(f"[link {c.get('name') or ''} {c.get('uri') or ''}]")
        else:
            parts.append(f"[{c.get('type')} content not shown]")
    if not parts and result.get("structuredContent") is not None:
        parts.append(json.dumps(result["structuredContent"], indent=1)[:MAX_OUT])
    text = "\n".join(parts).strip() or "(the tool returned nothing)"
    if len(text) > MAX_OUT:
        text = text[:MAX_OUT] + f"\n... [{len(text) - MAX_OUT} more characters cut]"
    return text


def tool_of(server, name):
    return next((t for t in server.get("tools") or [] if t["name"] == name), None)


def is_trusted(args):
    """mcp_call without approval: only tools you marked as safe."""
    try:
        server = find(args.get("server"))
    except McpError:
        return False
    return str(args.get("tool") or "") in (server.get("trusted") or [])


def check_call(args):
    server = find(args.get("server"))
    if not server.get("tools"):
        raise McpError(f"{server['name']} has no tool list yet. Open Connections and press Test.")
    if not tool_of(server, str(args.get("tool") or "")):
        raise McpError(f"{server['name']} has no tool '{args.get('tool')}'. Tools: "
                       + ", ".join(t["name"] for t in server["tools"][:40]))
    a = args.get("arguments", {})
    if isinstance(a, str):
        try:
            a = json.loads(a or "{}")
        except ValueError:
            raise McpError("arguments must be a JSON object")
    if not isinstance(a, dict):
        raise McpError("arguments must be a JSON object")
    return server, a


async def call(args, timeout=90):
    server, arguments = check_call(args)
    _, result = await session(server, "tools/call", {"name": str(args["tool"]), "arguments": arguments},
                              timeout=timeout)
    update(server["id"], calls=int(server.get("calls") or 0) + 1)
    text = format_result(result or {})
    if (result or {}).get("isError"):
        raise McpError(f"{args['tool']} reported an error: {text[:1500]}")
    return text


def describe_for_agents(detail=False, only=None):
    items = [s for s in load() if s.get("enabled", True) and (only is None or s["id"] == only)]
    if not items:
        return "No MCP servers are connected."
    lines = ["MCP servers (use mcp_call with server, tool and arguments):"]
    for s in items:
        tools = s.get("tools") or []
        lines.append(f"- {s['id']}: {s['name']} ({len(tools)} tools)")
        for t in tools[:60]:
            line = f"    - {t['name']}: {t['description'][:200]}"
            if detail:
                props = (t.get("input_schema") or {}).get("properties") or {}
                req = set((t.get("input_schema") or {}).get("required") or [])
                if props:
                    line += "\n      arguments: " + ", ".join(
                        f"{k}{'*' if k in req else ''} ({(v or {}).get('type', 'any')})" for k, v in list(props.items())[:20])
            lines.append(line)
    return "\n".join(lines)
