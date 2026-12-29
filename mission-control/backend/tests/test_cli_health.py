"""CLI health from real answers, and the Antigravity CLI event format."""
import json

from app.providers import cli


def test_antigravity_events():
    p = cli.antigravity
    state = {"text": False, "usage": None, "cost": None, "error": None}
    out = list(p.translate({"event": "init", "cwd": "/x"}, state))
    out += list(p.translate({"event": "step_update", "step_type": "agent_response", "text_delta": "Hel"}, state))
    out += list(p.translate({"event": "step_update", "step_type": "tool", "tool_name": "x"}, state))
    out += list(p.translate({"event": "step_update", "step_type": "agent_response", "text_delta": "lo"}, state))
    out += list(p.translate({"event": "result", "status": "SUCCESS", "response": "Hello",
                             "usage": {"input_tokens": 5, "output_tokens": 2}}, state))
    text = "".join(json.loads(x[6:])["choices"][0]["delta"].get("content", "") for x in out)
    assert text == "Hello" and state["usage"] == {"prompt_tokens": 5, "completion_tokens": 2}
    s2 = {"text": False, "usage": None, "cost": None, "error": None}
    list(p.translate({"event": "result", "status": "ERROR", "error": "authentication required"}, s2))
    assert s2["error"] == "authentication required"
    line = json.loads(p.stdin_text("hi", ""))
    assert line["event"] == "user" and line["message"]["content"].endswith("hi")
    cmd = p.command("agy", "default", "", "/tmp")
    assert "--input-format" in cmd and "-p" not in cmd


def test_failed_answer_marks_cli_not_working(tmp_path, monkeypatch):
    monkeypatch.setattr(cli, "_health_file", lambda: tmp_path / "cli-health.json")
    g = cli.antigravity
    monkeypatch.setattr(g, "path", lambda: "/usr/bin/true")
    monkeypatch.setattr(g, "_run", lambda args, timeout=15: (0, "1.6.0"))
    monkeypatch.setattr(g, "auth", lambda exe: (True, "Google account", True))
    monkeypatch.setattr(g, "auth_changed_at", lambda: 1.0)
    assert g.status()["state"] == "ready"
    cli.record_run("antigravity", False, "This client is no longer supported")
    st = g.status()
    assert st["state"] == "failing" and "no longer supported" in st["message"]
    cli.record_run("antigravity", True)
    assert g.status()["state"] == "ready"


def test_broken_cli_leaves_routing(tmp_path, monkeypatch):
    monkeypatch.setattr(cli, "_health_file", lambda: tmp_path / "cli-health.json")
    c = cli.claude_code if hasattr(cli, "claude_code") else cli.CLI_PROVIDERS["claude_code"]
    monkeypatch.setattr(c, "path", lambda: "/usr/bin/true")
    monkeypatch.setattr(c, "auth_changed_at", lambda: None)
    assert c.available()
    cli.record_run(c.id, False, "boom")
    assert not c.available()
    data = cli.last_runs()
    data[c.id]["at"] -= 7200          # an old failure no longer blocks it
    (tmp_path / "cli-health.json").write_text(json.dumps(data))
    assert c.available()


def test_antigravity_documented_nested_events():
    """agy puts each payload under a key named after the event."""
    p = cli.antigravity
    state = {"text": False, "usage": None, "cost": None, "error": None}
    out = list(p.translate({"event": "init", "init": {"cwd": "/x"}}, state))
    out += list(p.translate({"event": "step_update", "step_update": {
        "step_index": 1, "state": "ACTIVE", "step_type": "agent_response", "text_delta": "Jestem "}}, state))
    out += list(p.translate({"event": "step_update", "step_update": {
        "step_index": 1, "state": "DONE", "step_type": "agent_response", "text_delta": "Gemini."}}, state))
    out += list(p.translate({"event": "result", "result": {"status": "SUCCESS", "response": "Jestem Gemini.",
                                                           "usage": {"input_tokens": 9, "output_tokens": 3}}}, state))
    text = "".join(json.loads(x[6:])["choices"][0]["delta"].get("content", "") for x in out)
    assert text == "Jestem Gemini." and state["usage"]["completion_tokens"] == 3
    s2 = {"text": False, "usage": None, "cost": None, "error": None}
    list(p.translate({"event": "result", "result": {"status": "ERROR", "error": "quota exceeded"}}, s2))
    assert s2["error"] == "quota exceeded"


def test_empty_cli_answer_is_an_error(tmp_path, monkeypatch):
    import asyncio
    import sys
    monkeypatch.setattr(cli, "_health_file", lambda: tmp_path / "cli-health.json")
    p = cli.antigravity
    monkeypatch.setattr(p, "path", lambda: sys.executable)
    monkeypatch.setattr(p, "home_dir", lambda: tmp_path)
    monkeypatch.setattr(p, "command", lambda exe, model, system, workdir: [
        exe, "-c", "import sys; sys.stdin.read(); print('{\"event\": \"result\", \"result\": {\"status\": \"SUCCESS\"}}')"])

    async def run():
        async for _ in p.stream([{"role": "user", "content": "hi"}], None):
            pass
    try:
        asyncio.run(run())
        raise AssertionError("no error")
    except cli.CliError as exc:
        assert "without an answer" in str(exc)
    assert cli.last_runs()["antigravity"]["ok"] is False
