"""Any AI command line tool as an engine (connection type cli) + cloud templates."""
import json

import pytest

from tests.test_gateway_persistence import HEADERS, client, fake  # noqa: F401
from app.providers import cli as cli_base
from app.providers.custom_cli import build_args
from app.services import connections

FAKE_GROK = r'''#!/usr/bin/env python3
import json, os, sys
open(os.path.join(os.getcwd(), "call.json"), "w").write(json.dumps({"args": sys.argv[1:], "key": os.environ.get("XAI_API_KEY")}))
print(json.dumps({"text": "Grok says hi", "usage": {"input_tokens": 12, "output_tokens": 3}}))
'''
FAKE_PLAIN = r'''#!/usr/bin/env python3
import sys
data = sys.stdin.read()
print("echo:" + data.strip().splitlines()[-1])
'''


@pytest.fixture
def cli_env(client, tmp_path, monkeypatch):  # noqa: F811
    client.app.include_router(connections.router)
    monkeypatch.setattr(connections, "CONNECTIONS_FILE", tmp_path / "conn.json")
    bindir = tmp_path / "bin"
    bindir.mkdir()
    for name, body in (("grok", FAKE_GROK), ("plainai", FAKE_PLAIN)):
        (bindir / name).write_text(body)
        (bindir / name).chmod(0o755)
    monkeypatch.setenv("PATH", f"{bindir}:/usr/bin:/bin")
    monkeypatch.setenv("XAI_API_KEY", "should-not-leak")
    monkeypatch.setattr(cli_base, "EXTRA_PATHS", [])
    monkeypatch.setattr(cli_base, "_found", {})
    from app.services import masking
    masking.save({"enabled": True})
    return client


def test_build_args_drops_empty_model():
    assert build_args(["-p", "{prompt}", "-m", "{model}"], "hi", None, "") == ["-p", "hi"]
    assert build_args(["-p", "{prompt}", "-m", "{model}"], "hi", "grok-4", "") == ["-p", "hi", "-m", "grok-4"]


def test_command_line_tool_chat(cli_env):
    c = cli_env
    tpl = {"command": "grok", "args": ["-p", "{prompt}", "--output-format", "plain", "-m", "{model}"],
           "output": "plain", "json_field": ""}
    r = c.post("/api/v1/connections", headers=HEADERS, json={
        "name": "Grok", "type": "cli", "command": tpl["command"], "args": tpl["args"],
        "output": tpl["output"], "json_field": tpl["json_field"]})
    assert r.status_code == 201, r.text
    conn = r.json()
    assert conn["local"] is False and conn["base_url"] == "cli://grok"
    assert c.post(f"/api/v1/connections/{conn['id']}/test", headers=HEADERS).json()["ok"] is True
    r = c.post("/api/v1/ai/chat", headers=HEADERS, json={
        "provider": conn["provider"], "model": "default",
        "messages": [{"role": "user", "content": "hello grok, password=SuperSecret123"}]})
    assert r.status_code == 200, r.text
    assert "Grok says hi" in r.text and "data: [DONE]" in r.text
    from app.core.config import DATA_DIR
    call = json.loads((DATA_DIR / "cli" / conn["id"] / "call.json").read_text())
    assert call["key"] is None                       # API keys never reach the CLI
    assert "-m" not in call["args"]                  # no model chosen
    sent = call["args"][call["args"].index("-p") + 1]
    assert "SuperSecret123" not in sent and "[[SECRET_1]]" in sent   # masked like any cloud engine


def test_plain_stdin_cli_and_validation(cli_env):
    c = cli_env
    r = c.post("/api/v1/connections", headers=HEADERS, json={
        "name": "Plain", "type": "cli", "command": "plainai", "args": [], "output": "plain"})
    assert r.status_code == 201
    r = c.post("/api/v1/ai/chat", headers=HEADERS, json={
        "provider": r.json()["provider"], "model": "default", "messages": [{"role": "user", "content": "ping"}]})
    assert "echo:ping" in r.text
    bad = c.post("/api/v1/connections", headers=HEADERS, json={
        "name": "Bad", "type": "cli", "command": "rm -rf /; x", "args": []})
    assert bad.status_code == 422


def test_cloud_templates_have_urls(cli_env):
    urls = cli_env.get("/api/v1/connections", headers=HEADERS).json()["default_urls"]
    assert urls["xai"] == "https://api.x.ai/v1" and urls["groq"].startswith("https://api.groq.com")
    assert urls["openrouter"] == "https://openrouter.ai/api/v1"
