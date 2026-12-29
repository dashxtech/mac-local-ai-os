"""MCP servers: stdio session, tool list, calls, approvals and the admin API."""
import json
import sys

import pytest

from tests.test_gateway_persistence import HEADERS, client, fake  # noqa: F401
from app.agents import tools
from app.integrations import mcp, mcp_api
from app.services import vault

FAKE_SERVER = r'''
import json, os, sys
def out(o): sys.stdout.write(json.dumps(o) + "\n"); sys.stdout.flush()
print("starting up (log line on stdout)", flush=True)
for line in sys.stdin:
    m = json.loads(line)
    if m.get("method") == "initialize":
        out({"jsonrpc": "2.0", "id": m["id"], "result": {"protocolVersion": "2025-06-18",
             "capabilities": {"tools": {}}, "serverInfo": {"name": "fake", "version": "1.2"}}})
    elif m.get("method") == "tools/list":
        out({"jsonrpc": "2.0", "method": "notifications/message", "params": {}})
        out({"jsonrpc": "2.0", "id": m["id"], "result": {"tools": [
            {"name": "echo", "description": "Echo text", "inputSchema": {"type": "object",
             "properties": {"text": {"type": "string"}}, "required": ["text"]},
             "annotations": {"readOnlyHint": True}},
            {"name": "boom", "description": "Always fails", "inputSchema": {"type": "object"}}]}})
    elif m.get("method") == "tools/call":
        p = m["params"]
        if p["name"] == "boom":
            out({"jsonrpc": "2.0", "id": m["id"], "result": {"isError": True,
                 "content": [{"type": "text", "text": "kaboom"}]}})
        else:
            out({"jsonrpc": "2.0", "id": m["id"], "result": {"content": [
                {"type": "text", "text": "echo: " + p["arguments"]["text"] + " token=" + str(os.environ.get("FAKE_TOKEN"))}]}})
'''


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.setenv("LOCAL_AI_VAULT_DIR", str(tmp_path / "vault"))
    monkeypatch.setattr(vault, "META_FILE", tmp_path / "vault.json")
    monkeypatch.setattr(mcp, "FILE", tmp_path / "mcp.json")
    script = tmp_path / "server.py"
    script.write_text(FAKE_SERVER)
    return script


@pytest.fixture
def c(client, env):  # noqa: F811
    client.app.include_router(mcp_api.router)
    return client


def test_check_validates():
    with pytest.raises(mcp.McpError):
        mcp.check({"name": "x", "transport": "http", "url": "http://example.com/mcp"})
    ok = mcp.check({"name": "x", "transport": "http", "url": "http://127.0.0.1:3000/mcp"})
    assert ok["header"] == "Authorization"
    s = mcp.check({"name": "Mem", "transport": "stdio", "command": "npx -y @modelcontextprotocol/server-memory"})
    assert s["command"] == "npx" and s["args"] == ["-y", "@modelcontextprotocol/server-memory"]
    with pytest.raises(mcp.McpError):
        mcp.check({"name": "x", "transport": "stdio", "command": "x", "env": {"bad name": "1"}})


def test_api_add_test_call_and_trust(c, env):
    r = c.post("/api/v1/mcp", headers=HEADERS, json={
        "name": "Fake tools", "transport": "stdio", "command": sys.executable, "args": [str(env)],
        "secret_env": "FAKE_TOKEN", "secret": "s3cret"})
    assert r.status_code == 201, r.text
    body = r.json()
    assert body["test"]["ok"] is True and body["test"]["tools"] == 2
    assert body["has_secret"] is True and "s3cret" not in r.text
    assert body["server_info"]["version"] == "1.2"
    sid = body["id"]

    agent = {"id": "a", "approval_mode": "dangerous"}
    args = {"server": sid, "tool": "echo", "arguments": {"text": "hi"}}
    assert tools.needs_approval(agent, "mcp_call", args) is True
    with pytest.raises(tools.ToolError):
        tools.check_args("mcp_call", {"server": sid, "tool": "nope"})

    import asyncio
    out = asyncio.run(tools.execute("mcp_call", args, agent, "/tmp"))
    assert out == "echo: hi token=s3cret"
    with pytest.raises(tools.ToolError, match="kaboom"):
        asyncio.run(tools.execute("mcp_call", {"server": sid, "tool": "boom"}, agent, "/tmp"))
    listing = asyncio.run(tools.execute("mcp_list", {}, agent, "/tmp"))
    assert "echo" in listing and "text* (string)" in listing

    r = c.put(f"/api/v1/mcp/{sid}", headers=HEADERS, json={"trusted": ["echo", "unknown"]})
    assert r.json()["trusted"] == ["echo"]
    assert tools.needs_approval(agent, "mcp_call", args) is False
    assert tools.needs_approval({"approval_mode": "all"}, "mcp_call", args) is True
    assert tools.needs_approval(agent, "mcp_call", {**args, "tool": "boom"}) is True

    assert c.get("/api/v1/mcp", headers=HEADERS).json()["servers"][0]["calls"] == 2
    assert c.delete(f"/api/v1/mcp/{sid}", headers=HEADERS).json()["ok"] is True
    assert c.get("/api/v1/mcp", headers=HEADERS).json()["servers"] == []


def test_broken_server_reports_error(c, env, tmp_path):
    bad = tmp_path / "bad.py"
    bad.write_text("import sys; sys.stderr.write('missing module foo'); sys.exit(3)")
    r = c.post("/api/v1/mcp", headers=HEADERS, json={
        "name": "Broken", "transport": "stdio", "command": sys.executable, "args": [str(bad)]})
    assert r.json()["test"]["ok"] is False
    assert "missing module foo" in r.json()["last_error"]


def test_sse_parsing():
    text = 'event: message\ndata: {"jsonrpc":"2.0","id":2,"result":{"ok":1}}\n\n'
    assert list(mcp._sse_messages(text))[0]["result"] == {"ok": 1}
