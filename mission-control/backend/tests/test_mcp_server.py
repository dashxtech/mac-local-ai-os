"""Mac Local AI OS as an MCP server: stdio protocol, tools, settings API."""
import asyncio
import json
import subprocess
import sys

import pytest

from tests.test_gateway_persistence import HEADERS, client, fake  # noqa: F401
from app import mcp_server
from app.integrations import mcp, mcp_server_api


@pytest.fixture
def fake_app(monkeypatch):
    calls = []
    tasks = {}

    def http(method, path, body):
        calls.append((method, path, body))
        if path == "/mcp-server/settings":
            return {"enabled": True, "tools": None}
        if path == "/engines":
            return {"agents_engine": "conn:ollama", "engines": [
                {"id": "ollama", "name": "Ollama", "kind_name": "Ollama", "reachable": True,
                 "models": [{"id": "qwen3:8b", "loaded": True, "size_gb": 5.2}]}]}
        if path == "/ai/chat":
            return {"choices": [{"message": {"content": "local answer"}}]}
        if path == "/agents/tasks" and method == "POST":
            tasks["t1"] = {"id": "t1", "agent_id": body["agent_id"], "title": body["title"],
                           "status": "completed", "result": "done it", "approvals": []}
            return tasks["t1"]
        if path.startswith("/agents/tasks/"):
            return tasks[path.rsplit("/", 1)[1]]
        if path == "/knowledge/collections":
            return {"collections": [{"id": "docs"}]}
        if path == "/knowledge/search":
            return {"results": [{"title": "Runbook", "source": "runbook.md", "text": "restart the router"}]}
        if path == "/mcp-server/calls":
            return {"ok": True}
        raise mcp_server.ToolFailure(f"unexpected {path}")

    monkeypatch.setattr(mcp_server, "HTTP", http)
    return calls


def rpc(method, params=None, mid=1):
    return mcp_server.handle({"jsonrpc": "2.0", "id": mid, "method": method, "params": params or {}})


def test_initialize_and_list(fake_app):
    r = rpc("initialize", {"protocolVersion": "2025-06-18", "clientInfo": {"name": "claude-code"}})
    assert r["result"]["protocolVersion"] == "2025-06-18"
    assert r["result"]["serverInfo"]["name"] == "mac-local-ai-os"
    assert rpc("initialize", {"protocolVersion": "1999-01-01"})["result"]["protocolVersion"] == mcp_server.PROTOCOLS[0]
    names = [t["name"] for t in rpc("tools/list")["result"]["tools"]]
    assert {"ask_local_model", "run_agent_task", "search_knowledge", "system_status"} <= set(names)
    assert "approve" not in " ".join(names)
    assert mcp_server.handle({"jsonrpc": "2.0", "method": "notifications/initialized"}) is None
    assert rpc("nope/x")["error"]["code"] == -32601


def test_tools(fake_app):
    r = rpc("tools/call", {"name": "ask_local_model", "arguments": {"prompt": "hi"}})["result"]
    assert r["content"][0]["text"] == "local answer" and not r["isError"]
    chat = [c for c in fake_app if c[1] == "/ai/chat"][0][2]
    assert chat["provider"] == "conn:ollama" and chat["stream"] is False
    r = rpc("tools/call", {"name": "run_agent_task", "arguments": {"task": "check the router", "wait_seconds": 5}})["result"]
    assert "completed" in r["content"][0]["text"] and "done it" in r["content"][0]["text"]
    r = rpc("tools/call", {"name": "search_knowledge", "arguments": {"query": "router"}})["result"]
    assert "Runbook - runbook.md" in r["content"][0]["text"]
    r = rpc("tools/call", {"name": "get_agent_task", "arguments": {"task_id": "../etc"}})["result"]
    assert r["isError"]
    assert any(c[1] == "/mcp-server/calls" for c in fake_app)


def test_turned_off(monkeypatch):
    monkeypatch.setattr(mcp_server, "HTTP", lambda m, p, b: {"enabled": False, "tools": None})
    assert rpc("tools/list")["result"]["tools"] == []
    r = rpc("tools/call", {"name": "list_agents", "arguments": {}})["result"]
    assert r["isError"] and "turned off" in r["content"][0]["text"]


def test_limited_tools(monkeypatch):
    monkeypatch.setattr(mcp_server, "HTTP", lambda m, p, b: {"enabled": True, "tools": ["system_status"]}
                        if p == "/mcp-server/settings" else {})
    assert [t["name"] for t in rpc("tools/list")["result"]["tools"]] == ["system_status"]
    assert rpc("tools/call", {"name": "run_agent_task", "arguments": {"task": "x"}})["result"]["isError"]


def test_stdio_with_our_own_mcp_client(tmp_path):
    """Real process, spoken to by the app's MCP client; app not running -> clear error."""
    server = {"id": "self", "transport": "stdio", "command": sys.executable,
              "args": [str(mcp_server_api.SCRIPT)],
              "env": {"LOCAL_AI_CONFIG_DIR": str(tmp_path), "LOCAL_AI_URL": "http://127.0.0.1:9"}}
    info, listed = asyncio.run(mcp.session(server, "tools/list", {}, timeout=20))
    assert info["serverInfo"]["name"] == "mac-local-ai-os"
    assert len(listed["tools"]) == len(mcp_server.TOOLS)
    _, res = asyncio.run(mcp.session(server, "tools/call", {"name": "system_status", "arguments": {}}, timeout=20))
    assert res["isError"] and "not been started" in res["content"][0]["text"]


def test_script_runs_on_old_python():
    import ast
    ast.parse(mcp_server_api.SCRIPT.read_text(), feature_version=(3, 9))


@pytest.fixture
def c(client, tmp_path, monkeypatch):  # noqa: F811
    monkeypatch.setattr(mcp_server_api, "SETTINGS_FILE", tmp_path / "mcp-server.json")
    client.app.include_router(mcp_server_api.router)
    return client


def test_api(c, monkeypatch):
    r = c.get("/api/v1/mcp-server", headers=HEADERS)
    assert r.status_code == 200
    d = r.json()
    assert d["enabled"] is True and d["tools"] is None and d["script_exists"]
    assert "claude mcp add --scope user mac-local-ai-os" in d["snippets"]["claude_code"]
    assert json.loads(d["snippets"]["json"])["mcpServers"]["mac-local-ai-os"]["args"] == [d["script"]]
    r = c.put("/api/v1/mcp-server", headers=HEADERS, json={"enabled": True, "tools": ["system_status", "list_models"]})
    assert r.status_code == 200 and r.json()["tools"] == ["system_status", "list_models"]
    assert c.put("/api/v1/mcp-server", headers=HEADERS, json={"enabled": True, "tools": ["rm_rf"]}).status_code == 422
    assert c.get("/api/v1/mcp-server/settings", headers=HEADERS).json()["tools"] == ["system_status", "list_models"]
    r = c.post("/api/v1/mcp-server/calls", headers=HEADERS, json={"tool": "system_status", "client": "claude-code"})
    assert r.status_code == 201
    assert c.get("/api/v1/mcp-server", headers=HEADERS).json()["usage"][0]["client"] == "claude-code"


def test_install_runs_client_command(c, monkeypatch):
    from app.providers import cli
    seen = {}
    monkeypatch.setattr(cli, "find_binary", lambda name: f"/usr/bin/{name}")

    def run(args, **kw):
        seen["args"] = args
        return subprocess.CompletedProcess(args, 0, "Added stdio MCP server", "")
    monkeypatch.setattr(mcp_server_api, "RUN", run)
    r = c.post("/api/v1/mcp-server/install", headers=HEADERS, json={"client": "claude_code"})
    assert r.status_code == 200 and r.json()["ok"], r.text
    assert seen["args"][:6] == ["/usr/bin/claude", "mcp", "add", "--scope", "user", "mac-local-ai-os"]
    assert "claude_code" in c.get("/api/v1/mcp-server", headers=HEADERS).json()["added"]
