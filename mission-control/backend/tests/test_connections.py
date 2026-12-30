"""Phase 3 (164A-J): vault, connections, adapters, policies, audit."""
import json
import os

import httpx
import pytest

from tests.test_gateway_persistence import HEADERS, client, fake  # noqa: F401
from app.providers import http_api
from app.services import audit_log, connections, policies, vault


@pytest.fixture
def phase3(client, tmp_path, monkeypatch):  # noqa: F811
    for r in (vault.router, connections.router, policies.router,
              audit_log.make_router()):
        client.app.include_router(r)
    monkeypatch.setenv("LOCAL_AI_VAULT_DIR", str(tmp_path / "vault"))
    monkeypatch.setattr(vault, "META_FILE", tmp_path / "vault.json")
    monkeypatch.setattr(connections, "CONNECTIONS_FILE", tmp_path / "conn.json")
    monkeypatch.setattr(policies, "POLICIES_FILE", tmp_path / "policies.json")
    monkeypatch.setattr(audit_log, "AUDIT_FILE", tmp_path / "audit.jsonl")
    return client


class Upstream:
    """Fake OpenAI compatible + Anthropic API."""

    def __init__(self):
        self.requests = []

    def handler(self, request):
        self.requests.append(request)
        path = request.url.path
        if path.endswith("/models"):
            if request.headers.get("authorization") == "Bearer bad":
                return httpx.Response(401, json={"error": "no"})
            return httpx.Response(200, json={"data": [{"id": "m1"}, {"id": "m2"}]})
        body = json.loads(request.content)
        if path.endswith("/messages"):
            events = [
                {"type": "message_start", "message": {"usage": {"input_tokens": 7}}},
                {"type": "content_block_delta",
                 "delta": {"type": "thinking_delta", "thinking": "hmm"}},
                {"type": "content_block_delta",
                 "delta": {"type": "text_delta", "text": "Cześć"}},
                {"type": "message_delta", "delta": {"stop_reason": "end_turn"},
                 "usage": {"output_tokens": 3}},
                {"type": "message_stop"},
            ]
            text = "".join(f"event: {e['type']}\ndata: {json.dumps(e)}\n\n"
                           for e in events)
            return httpx.Response(200, content=text.encode(),
                                  headers={"content-type": "text/event-stream"})
        assert body["stream"] is True
        lines = [
            "data: " + json.dumps({"choices": [{"delta": {"content": "Hi " + body["model"]}}]}),
            "",
            "data: " + json.dumps({"choices": [{"delta": {}, "finish_reason": "stop"}],
                                   "usage": {"completion_tokens": 2, "prompt_tokens": 4}}),
            "",
            "data: [DONE]",
            "",
        ]
        return httpx.Response(200, content="\n".join(lines).encode(),
                              headers={"content-type": "text/event-stream"})


@pytest.fixture
def upstream(monkeypatch):
    up = Upstream()
    monkeypatch.setattr(http_api.HttpProvider, "transport",
                        httpx.MockTransport(up.handler))
    return up


def add_secret(c, name, value):
    r = c.put(f"/api/v1/vault/{name}", headers=HEADERS,
              json={"name": name, "value": value})
    assert r.status_code == 200, r.text
    return r.json()


def test_vault_masks_and_never_returns_value(phase3, tmp_path):
    c = phase3
    item = add_secret(c, "openai-key", "sk-abcdefghijklmnop1234")
    assert item["masked"].endswith("1234")
    listing = c.get("/api/v1/vault", headers=HEADERS).json()
    assert listing["backend"] == "file"
    assert "sk-abcdef" not in json.dumps(listing)
    path = tmp_path / "vault" / "openai-key"
    assert oct(os.stat(path).st_mode & 0o777) == "0o600"
    assert vault.get_secret("openai-key") == "sk-abcdefghijklmnop1234"
    assert c.put("/api/v1/vault/Bad Name", headers=HEADERS,
                 json={"name": "Bad Name", "value": "x"}).status_code == 422
    events = [e["event"] for e in audit_log.read()]
    assert "vault.create" in events
    assert "sk-abc" not in (tmp_path / "audit.jsonl").read_text()


def test_vault_requires_auth(phase3):
    assert phase3.get("/api/v1/vault").status_code == 401


def test_connection_validation(phase3):
    c = phase3
    bad = [
        {"name": "x", "type": "openai_compatible", "base_url": "ftp://a"},
        {"name": "x", "type": "openai", "base_url": "http://api.example.com/v1"},
        {"name": "x", "type": "openai", "base_url": "https://u:p@api.example.com/v1"},
        {"name": "x", "type": "openai", "local": True},
        {"name": "x", "type": "openai", "secret_ref": "missing"},
        {"name": "x", "type": "nope"},
    ]
    for body in bad:
        assert c.post("/api/v1/connections", headers=HEADERS,
                      json=body).status_code == 422, body
    r = c.post("/api/v1/connections", headers=HEADERS,
               json={"name": "Ollama", "type": "ollama"})
    assert r.status_code == 201
    assert r.json()["local"] is True
    assert r.json()["base_url"] == "http://127.0.0.1:11434/v1"
    assert r.json()["provider"] == "conn:ollama"


def test_secret_in_use_cannot_be_deleted(phase3):
    c = phase3
    add_secret(c, "anthropic", "sk-ant-0123456789abcdef")
    r = c.post("/api/v1/connections", headers=HEADERS,
               json={"name": "Claude API", "type": "anthropic",
                     "secret_ref": "anthropic"})
    assert r.status_code == 201
    assert c.delete("/api/v1/vault/anthropic", headers=HEADERS).status_code == 409
    assert c.delete("/api/v1/connections/claude-api", headers=HEADERS).status_code == 204
    assert c.delete("/api/v1/vault/anthropic", headers=HEADERS).status_code == 204


def test_health_check(phase3, upstream):
    c = phase3
    add_secret(c, "good", "goodkey-123456")
    add_secret(c, "bad", "bad")
    c.post("/api/v1/connections", headers=HEADERS,
           json={"name": "A", "type": "openai", "secret_ref": "good"})
    c.post("/api/v1/connections", headers=HEADERS,
           json={"name": "B", "type": "openai", "secret_ref": "bad"})
    ok = c.post("/api/v1/connections/a/test", headers=HEADERS).json()
    assert ok["ok"] and ok["models"] == 2
    assert upstream.requests[-1].headers["authorization"] == "Bearer goodkey-123456"
    fail = c.post("/api/v1/connections/b/test", headers=HEADERS).json()
    assert not fail["ok"] and "401" in fail["error"]


def chat(c, provider, prompt="hello", **extra):
    return c.post("/api/v1/ai/chat", headers=HEADERS, json={
        "provider": provider, "model": extra.pop("model", None),
        "messages": [{"role": "user", "content": prompt}], **extra})


def test_chat_through_local_connection(phase3, upstream):
    c = phase3
    c.post("/api/v1/connections", headers=HEADERS,
           json={"name": "LM", "type": "lmstudio", "default_model": "m2"})
    r = chat(c, "conn:lm")
    assert r.status_code == 200, r.text
    assert "Hi m2" in r.text and "[DONE]" in r.text
    # local: no cloud audit, secrets allowed
    r = chat(c, "conn:lm", prompt="password=hunter2secret")
    assert r.status_code == 200
    assert not [e for e in audit_log.read() if e["event"] == "cloud.chat"]


def test_cloud_connection_policies(phase3, upstream):
    c = phase3
    add_secret(c, "anthropic", "sk-ant-0123456789abcdef")
    c.post("/api/v1/connections", headers=HEADERS,
           json={"name": "Claude API", "type": "anthropic",
                 "secret_ref": "anthropic", "models": ["claude-x"]})
    r = chat(c, "conn:claude-api", reasoning="high", max_tokens=32000)
    assert r.status_code == 200, r.text
    assert "Cze" in r.text and "hmm" in r.text and "[DONE]" in r.text
    sent = json.loads(upstream.requests[-1].content)
    assert sent["thinking"]["type"] == "enabled"
    assert upstream.requests[-1].headers["x-api-key"] == "sk-ant-0123456789abcdef"
    cloud = [e for e in audit_log.read() if e["event"] == "cloud.chat"]
    assert cloud and cloud[0]["details"]["provider"] == "conn:claude-api"
    assert "hello" not in json.dumps(cloud)

    # masked secrets go out as placeholders
    assert chat(c, "conn:claude-api", prompt="password=hunter2secret").status_code == 200
    # with masking off, secrets need explicit OK, and policy can forbid the OK
    assert chat(c, "conn:claude-api", prompt="password=hunter2secret", masking="off").status_code == 422
    assert chat(c, "conn:claude-api", prompt="password=hunter2secret",
                allow_sensitive=True, masking="off").status_code == 200
    p = c.get("/api/v1/security/policies", headers=HEADERS).json()
    p["allow_sensitive_override"] = False
    assert c.put("/api/v1/security/policies", headers=HEADERS, json=p).status_code == 200
    assert chat(c, "conn:claude-api", prompt="password=hunter2secret",
                allow_sensitive=True, masking="off").status_code == 403

    # local-only mode blocks every cloud provider, also the CLIs
    p["local_only"] = True
    c.put("/api/v1/security/policies", headers=HEADERS, json=p)
    assert chat(c, "conn:claude-api").status_code == 403
    assert chat(c, "claude_code").status_code == 403
    providers = c.get("/api/v1/ai/providers", headers=HEADERS).json()
    assert providers["local_only"] is True
    by_id = {x["id"]: x for x in providers["providers"]}
    assert by_id["splash"]["allowed"] and not by_id["conn:claude-api"]["allowed"]
    assert [e for e in audit_log.read() if e["event"] == "policy.update"]


def test_blocked_provider_and_unknown(phase3):
    c = phase3
    c.put("/api/v1/security/policies", headers=HEADERS,
          json={"blocked_providers": ["splash"]})
    assert chat(c, "splash").status_code == 403
    assert chat(c, "conn:nope").status_code == 404
    assert chat(c, "conn:../x").status_code == 422


def test_auto_routes_to_local_connection_when_splash_down(phase3, upstream, monkeypatch):
    from app.services import ai_gateway

    async def down():
        raise httpx.ConnectError("down")

    monkeypatch.setattr(ai_gateway.splash, "models", down)
    c = phase3
    c.post("/api/v1/connections", headers=HEADERS,
           json={"name": "Ollama", "type": "ollama"})
    r = chat(c, "auto", prompt="secret: password=hunter2secret")
    assert r.status_code == 200, r.text
    assert '"provider": "conn:ollama"' in r.text


def test_health_all(phase3, upstream):
    c = phase3
    c.post("/api/v1/connections", headers=HEADERS,
           json={"name": "LM", "type": "lmstudio"})
    rows = c.get("/api/v1/connections/health", headers=HEADERS).json()["providers"]
    ids = {r["provider"]: r for r in rows}
    assert ids["splash"]["ok"] and ids["conn:lm"]["ok"]
    assert "claude_code" in ids


def fake_cli(tmp_path, name, script):
    exe = tmp_path / "bin" / name
    exe.parent.mkdir(exist_ok=True)
    exe.write_text("#!/bin/sh\n" + script)
    exe.chmod(0o755)
    return str(exe)


def test_cli_status_custom_path_and_subscription(phase3, tmp_path, monkeypatch):
    from app.providers import cli
    monkeypatch.setattr(cli, "CLI_SETTINGS", tmp_path / "cli.json")
    monkeypatch.setattr(cli, "_login_shell_lookup", lambda name: None)
    monkeypatch.setattr(cli, "EXTRA_PATHS", [])
    monkeypatch.setenv("PATH", "/usr/bin:/bin")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-should-not-leak")
    c = phase3
    st = {x["id"]: x for x in c.get("/api/v1/connections/cli", headers=HEADERS).json()["clis"]}
    assert st["claude_code"]["state"] == "not_installed"
    assert "install.sh" in st["claude_code"]["install_command"]

    claude = fake_cli(tmp_path, "claude", '''
if [ "$1" = "--version" ]; then echo "2.1.400 (Claude Code)"; exit 0; fi
if [ -n "$ANTHROPIC_API_KEY" ]; then echo '{"loggedIn": true, "authMethod": "api_key"}'; exit 0; fi
echo '{"loggedIn": true, "authMethod": "claude.ai", "email": "me@example.com"}'
''')
    r = c.put("/api/v1/connections/cli/claude_code", headers=HEADERS, json={"path": "/nope/claude"})
    assert r.status_code == 422
    r = c.put("/api/v1/connections/cli/claude_code", headers=HEADERS, json={"path": claude})
    assert r.status_code == 200, r.text
    s = r.json()
    assert s["state"] == "ready" and s["path"] == claude and "subscription" in s["how"]
    assert s["version"].startswith("2.1.400")

    codex = fake_cli(tmp_path, "codex", '''
if [ "$1" = "--version" ]; then echo "codex-cli 0.99.0"; exit 0; fi
echo "Not logged in" >&2; exit 1
''')
    c.put("/api/v1/connections/cli/codex", headers=HEADERS, json={"path": codex})
    health = {p["provider"]: p for p in c.get("/api/v1/connections/health", headers=HEADERS).json()["providers"]}
    assert health["claude_code"]["ok"] is True
    assert health["codex"]["ok"] is False and "not signed in" in health["codex"]["error"]

    opened = []
    monkeypatch.setattr(cli, "open_terminal", opened.append)
    r = c.post("/api/v1/connections/cli/codex/terminal", headers=HEADERS, json={"action": "login"})
    assert r.status_code == 200, r.text
    assert opened == [f"{codex} login"]
    assert c.post("/api/v1/connections/cli/codex/terminal", headers=HEADERS, json={"action": "rm -rf"}).status_code == 422


def test_antigravity_in_agents_is_a_choice(phase3, tmp_path, monkeypatch):
    from app.agents import llm
    from app.providers import cli, retired
    monkeypatch.setattr(cli, "CLI_SETTINGS", tmp_path / "cli.json")
    monkeypatch.setattr(cli, "_login_shell_lookup", lambda name: None)
    moved = []
    monkeypatch.setattr(retired, "move_chat_only", lambda: moved.append(1) or [])
    url = "/api/v1/connections/cli/antigravity/agents"
    assert llm.chat_only("antigravity")
    assert phase3.put(url, headers=HEADERS, json={"allowed": True}).status_code == 422 and llm.chat_only("antigravity")
    logged = []
    monkeypatch.setattr("app.services.audit_log.record", lambda event, details=None, **k: logged.append((event, details)))
    r = phase3.put(url, headers=HEADERS, json={"allowed": True, "warning_accepted": True})
    assert logged[0][0] == "cli.antigravity_agents" and "own risk" in logged[0][1]["warning_accepted"]
    assert r.status_code == 200 and r.json()["status"]["chat_only"] is False
    assert not llm.chat_only("antigravity") and not moved
    r = phase3.put(url, headers=HEADERS, json={"allowed": False})
    assert r.json()["status"]["chat_only"] is True and llm.chat_only("antigravity") and moved


def test_cli_runs_without_api_keys(monkeypatch):
    from app.providers import cli
    monkeypatch.setenv("OPENAI_API_KEY", "sk-x")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-y")
    env = cli.clean_env()
    assert "OPENAI_API_KEY" not in env and "ANTHROPIC_API_KEY" not in env


def test_agent_gateways_count_as_cloud(phase3):
    c = phase3
    r = c.post("/api/v1/connections", headers=HEADERS, json={"name": "Hermes", "type": "hermes"})
    assert r.status_code == 201, r.text
    d = r.json()
    assert d["base_url"] == "http://127.0.0.1:8642/v1" and d["local"] is False
    assert d["default_model"] == "hermes-agent"
    r = c.post("/api/v1/connections", headers=HEADERS, json={"name": "Claw", "type": "openclaw"})
    assert r.status_code == 201 and r.json()["default_model"] == "openclaw/default"
    assert r.json()["local"] is False
