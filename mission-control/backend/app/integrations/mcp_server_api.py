"""/api/v1/mcp-server: Mac Local AI OS as an MCP server for other AI apps.

The server itself is app/mcp_server.py (stdio, started by the MCP client).
Here: on/off and per-tool switches, usage log, ready-made config snippets and
one-click "add to Claude Code / Codex" (only on the Mac itself).
"""
import json
import os
import shlex
import subprocess
import sys
import threading
import time
from pathlib import Path

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field

from app.core.config import DATA_DIR
from app.services import audit_log
from app.services.model_operations import authorize, check_local

router = APIRouter(prefix="/api/v1/mcp-server", tags=["mcp-server"], dependencies=[Depends(authorize)])

SETTINGS_FILE = DATA_DIR / "mcp-server.json"
SCRIPT = Path(__file__).resolve().parents[1] / "mcp_server.py"
NAME = "mac-local-ai-os"
_lock = threading.Lock()
RUN = subprocess.run


def python():
    return sys.executable


def load():
    try:
        data = json.loads(SETTINGS_FILE.read_text())
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def save(data):
    SETTINGS_FILE.parent.mkdir(parents=True, exist_ok=True)
    tmp = SETTINGS_FILE.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, indent=1))
    os.replace(tmp, SETTINGS_FILE)


def settings():
    from app.mcp_server import TOOLS
    d = load()
    tools = d.get("tools")
    if isinstance(tools, list):
        tools = [t for t in tools if t in TOOLS]
    else:
        tools = None  # all
    return {"enabled": d.get("enabled", True) is not False, "tools": tools}


def install_args(client):
    py, script = python(), str(SCRIPT)
    return {
        "claude_code": ("claude", ["mcp", "add", "--scope", "user", NAME, "--", py, script]),
        "codex": ("codex", ["mcp", "add", NAME, "--", py, script]),
    }[client]


def snippets():
    py, script = python(), str(SCRIPT)
    q = shlex.quote
    return {
        "claude_code": f"claude mcp add --scope user {NAME} -- {q(py)} {q(script)}",
        "codex": f'[mcp_servers.{NAME}]\ncommand = {json.dumps(py)}\nargs = [{json.dumps(script)}]',
        "json": json.dumps({"mcpServers": {NAME: {"command": py, "args": [script]}}}, indent=2),
    }


@router.get("/settings")
async def get_settings():
    return settings()


@router.get("")
async def overview():
    from app.mcp_server import TOOLS
    d = load()
    return {**settings(), "name": NAME, "python": python(), "script": str(SCRIPT),
            "script_exists": SCRIPT.is_file(), "snippets": snippets(),
            "all_tools": [{"name": n, "description": t[1], "read_only": t[4]} for n, t in TOOLS.items()],
            "usage": d.get("usage") or [], "added": d.get("added") or {}}


class Body(BaseModel):
    model_config = ConfigDict(extra="forbid")
    enabled: bool
    tools: list[str] | None = Field(default=None, max_length=50)


@router.put("")
async def put_settings(body: Body, request: Request):
    from app.mcp_server import TOOLS
    check_local(request)
    if body.tools is not None and any(t not in TOOLS for t in body.tools):
        raise HTTPException(422, "Unknown tool")
    with _lock:
        d = load()
        d["enabled"], d["tools"] = body.enabled, body.tools
        save(d)
    audit_log.record("mcp_server.settings", {"enabled": body.enabled, "tools": body.tools})
    return await overview()


class CallBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    tool: str = Field(max_length=60)
    client: str = Field(default="unknown", max_length=60)
    ok: bool = True
    seconds: float = Field(default=0, ge=0, le=86400)


@router.post("/calls", status_code=201)
async def record_call(body: CallBody):
    row = {"tool": body.tool, "client": body.client, "ok": body.ok,
           "seconds": body.seconds, "at": time.strftime("%Y-%m-%dT%H:%M:%S")}
    with _lock:
        d = load()
        d["usage"] = ([row] + (d.get("usage") or []))[:50]
        save(d)
    audit_log.record("mcp_server.call", row)
    return {"ok": True}


class InstallBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    client: str = Field(pattern="^(claude_code|codex)$")


@router.post("/install")
async def install(body: InstallBody, request: Request):
    """Run the client's own `mcp add` command (only from the Mac itself)."""
    import asyncio
    from app.providers.cli import clean_env, find_binary
    check_local(request)
    name, args = install_args(body.client)
    binary = await asyncio.to_thread(find_binary, name)
    if not binary:
        raise HTTPException(409, f"{name} is not installed on this Mac")

    def run():
        try:
            return RUN([binary, *args], capture_output=True, text=True, timeout=60, env=clean_env(),
                       cwd=str(Path.home()))
        except (OSError, subprocess.SubprocessError) as exc:
            raise HTTPException(502, f"Could not run {name}: {exc}")
    r = await asyncio.to_thread(run)
    out = ((r.stdout or "") + (r.stderr or "")).strip()[-1500:]
    ok = r.returncode == 0 or "already exists" in out.lower()
    if ok:
        with _lock:
            d = load()
            d.setdefault("added", {})[body.client] = time.strftime("%Y-%m-%dT%H:%M:%S")
            save(d)
    audit_log.record("mcp_server.install", {"client": body.client, "ok": ok})
    return {"ok": ok, "output": out}
