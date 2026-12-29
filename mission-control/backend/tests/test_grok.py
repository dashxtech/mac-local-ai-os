"""Grok Build as a subscription CLI (fake `grok` program, no account needed)."""
import json

import pytest

from tests.test_gateway_persistence import HEADERS, client, fake  # noqa: F401
from app.providers import cli
from app.providers import model_catalog as mc
from app.services import connections

FAKE = r'''#!/usr/bin/env python3
import json, os, sys
args = sys.argv[1:]
if args == ["--version"]:
    print("grok 0.9.1"); sys.exit()
prompt = open(args[args.index("--prompt-file") + 1]).read()
with open(os.environ["GROK_TEST_LOG"], "w") as f:
    json.dump({"args": args, "prompt": prompt, "key": os.environ.get("XAI_API_KEY"), "cwd": os.getcwd()}, f)
if "fail" in prompt:
    print(json.dumps({"type": "error", "message": "Not signed in. Run `grok login` to authenticate"})); sys.exit(1)
for e in ({"type": "thought", "data": "hmm"}, {"type": "text", "data": "Grok "}, {"type": "text", "data": "OK"},
          {"type": "usage", "usage": {"input_tokens": 99, "output_tokens": 99}},
          {"type": "end", "stopReason": "end_turn",
           "usage": {"input_tokens": 10, "cache_read_input_tokens": 5, "output_tokens": 2}}):
    print(json.dumps(e))
'''


@pytest.fixture
def env(client, tmp_path, monkeypatch):  # noqa: F811
    client.app.include_router(connections.router)
    bindir = tmp_path / "bin"
    bindir.mkdir()
    monkeypatch.setenv("PATH", f"{bindir}:/usr/bin:/bin")
    monkeypatch.setenv("SHELL", "/nonexistent")
    monkeypatch.setenv("GROK_HOME", str(tmp_path / "grok-home"))
    monkeypatch.setenv("GROK_TEST_LOG", str(tmp_path / "call.json"))
    monkeypatch.setenv("XAI_API_KEY", "should-not-leak")
    monkeypatch.setattr(cli, "EXTRA_PATHS", [])
    monkeypatch.setattr(cli, "_found", {})
    monkeypatch.setattr(cli, "_health_file", lambda: tmp_path / "cli-health.json")
    monkeypatch.setattr(mc, "FILE", tmp_path / "model-catalog.json")
    return client, tmp_path


def install(tmp_path, signed_in=True):
    (tmp_path / "bin" / "grok").write_text(FAKE)
    (tmp_path / "bin" / "grok").chmod(0o755)
    (tmp_path / "grok-home").mkdir()
    (tmp_path / "grok-home" / "auth.json").write_text('{"grok.com": {"key": "x"}}' if signed_in else "{}")
    cli._found.clear()


def card(c):
    return next(x for x in c.get("/api/v1/connections/cli", headers=HEADERS).json()["clis"] if x["id"] == "grok")


def chat(c, text):
    return c.post("/api/v1/ai/chat", headers=HEADERS, json={
        "provider": "grok", "model": "default", "messages": [{"role": "user", "content": text}]})


def test_card_is_listed_when_not_installed(env):
    c, _ = env
    s = card(c)
    assert s["state"] == "not_installed" and s["login_command"] == "grok login"
    assert s["install_command"].startswith("curl -fsSL https://")


def test_card_follows_the_sign_in(env):
    c, tmp = env
    install(tmp, signed_in=False)
    assert card(c)["state"] == "signed_out"
    (tmp / "grok-home" / "auth.json").write_text('{"grok.com": {"key": "x"}}')
    s = card(c)
    assert s["state"] == "ready" and s["version"] == "grok 0.9.1" and "x" not in s["how"]


def test_chat_only_answers(env):
    c, tmp = env
    install(tmp)
    r = chat(c, "hello, password=SuperSecret123")
    assert r.status_code == 200, r.text
    assert "Grok " in r.text and "OK" in r.text and "data: [DONE]" in r.text
    call = json.loads((tmp / "call.json").read_text())
    args = call["args"]
    assert call["key"] is None and "SuperSecret123" not in call["prompt"]
    assert "hello" in call["prompt"] and not any("hello" in a for a in args)
    denied = {args[i + 1] for i, a in enumerate(args) if a == "--deny"}
    assert {"Bash", "Read", "Edit", "MCPTool"} <= denied
    assert args[args.index("--sandbox") + 1] == "read-only"
    assert "-m" not in args and "--yolo" not in args and "--always-approve" not in args


def test_usage_counts_the_end_event_only():
    state = {"text": False, "usage": None, "cost": None, "error": None}
    for e in ({"type": "usage", "usage": {"input_tokens": 99}},
              {"type": "end", "usage": {"input_tokens": 10, "cache_read_input_tokens": 5, "output_tokens": 2}}):
        list(cli.grok.translate(e, state))
    assert state["usage"] == {"prompt_tokens": 15, "completion_tokens": 2}


def test_failed_answer_shows_on_the_card(env):
    c, tmp = env
    install(tmp)
    assert "grok login" in chat(c, "fail please").text
    assert card(c)["state"] == "failing"


def test_model_list():
    text = ("You are logged in with grok.com.\n\nDefault model: grok-4.7\n\nAvailable models:\n"
            "  * grok-4.7 (default)\n  - grok-code-2\n")
    assert [m["id"] for m in mc.parse_grok(text)] == ["grok-4.7", "grok-code-2"]
    with pytest.raises(mc.CatalogError, match="not signed in"):
        mc.parse_grok("You are not authenticated.\n\nAvailable models:\n  * grok-4.7 (default)\n")


def test_update_check_points_to_its_own_updater():
    from app.services import cli_updates
    kind, reason = cli_updates.how("grok", "/Users/me/.grok/bin/grok")
    assert kind is None and "grok update" in reason
