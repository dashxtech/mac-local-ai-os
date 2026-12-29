"""Model lists of the subscription CLIs refresh by themselves."""
import asyncio
import json
import time

import httpx
import pytest

from app.providers import model_catalog as mc
from app.providers.cli import CLI_PROVIDERS

PAGE = """
| API model name | Current state | Deprecated | Tentative retirement date |
| :---- | :---- | :---- | :---- |
| claude-fable-5-2 | Active | N/A | Not sooner than November 9, 2027 |
| claude-mythos-5-2 | Active | N/A | Not sooner than November 9, 2027 |
| claude-mythos-preview | Deprecated | June 9, 2026 | To be announced |
| claude-opus-5 | Active | N/A | Not sooner than July 24, 2027 |
| claude-opus-5-6 | Active | N/A | Not sooner than December 21, 2027 |
| claude-opus-5-5 | Active | N/A | Not sooner than September 22, 2027 |
| claude-opus-4-5-20251101 | Deprecated | November 23, 2026 | January 22, 2027 |
| claude-sonnet-5-6 | Active | N/A | Not sooner than December 21, 2027 |
| claude-sonnet-4-5-20250929 | Retired | September 30, 2026 | November 30, 2026 |
| claude-haiku-4-5-20251001 | Active | N/A | Not sooner than October 15, 2026 |

| Retirement date | Deprecated model | Recommended replacement |
| November 30, 2026 | `claude-sonnet-4-5-20250929` | `claude-sonnet-5-6` |
"""


@pytest.fixture
def installed(monkeypatch, tmp_path):
    for p in CLI_PROVIDERS.values():
        monkeypatch.setattr(p, "path", lambda: "/bin/cli")
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "claude"))
    monkeypatch.setenv("CODEX_HOME", str(tmp_path / "codex"))
    (tmp_path / "codex").mkdir()


def serve(monkeypatch, handler):
    monkeypatch.setattr(mc, "TRANSPORT", httpx.MockTransport(handler))


def listed(pid):
    return asyncio.run(CLI_PROVIDERS[pid].models())


def test_claude_lists_active_models_newest_first(installed, monkeypatch):
    serve(monkeypatch, lambda req: httpx.Response(200, text=PAGE))
    assert asyncio.run(mc.refresh("claude_code"))
    rows = listed("claude_code")
    assert [m["id"] for m in rows] == [
        "default", "claude-opus-5-6", "claude-sonnet-5-6", "claude-haiku-4-5-20251001", "claude-fable-5-2",
        "opus", "sonnet", "haiku", "fable", "claude-opus-5-5", "claude-opus-5"]
    names = {m["id"]: m["name"] for m in rows}
    assert names["claude-opus-5-6"] == "Opus 5.6" and names["claude-opus-5"] == "Opus 5"
    assert names["claude-haiku-4-5-20251001"] == "Haiku 4.5"


@pytest.mark.parametrize("answer", [httpx.Response(500), httpx.Response(200, text="<html>new layout</html>")])
def test_failed_check_keeps_the_last_good_list(installed, monkeypatch, answer):
    serve(monkeypatch, lambda req: httpx.Response(200, text=PAGE.replace("5-6", "5-9")))
    asyncio.run(mc.refresh("claude_code"))
    serve(monkeypatch, lambda req: answer)
    assert not asyncio.run(mc.refresh("claude_code"))
    assert "claude-opus-5-9" in [m["id"] for m in listed("claude_code")]
    assert mc.info("claude_code")["error"]
    now = time.time()
    assert not mc.due("claude_code", now + 60) and mc.due("claude_code", now + mc.RETRY + 1)


def test_due_after_the_interval(installed, monkeypatch):
    assert mc.due("claude_code")
    serve(monkeypatch, lambda req: httpx.Response(200, text=PAGE))
    asyncio.run(mc.refresh("claude_code"))
    now = time.time()
    assert not mc.due("claude_code", now + mc.RETRY + 1) and mc.due("claude_code", now + mc.REFRESH + 1)


def test_local_only_asks_nobody(installed, monkeypatch):
    from app.services import policies
    monkeypatch.setattr(policies, "load", lambda: policies.Policies(local_only=True))
    serve(monkeypatch, lambda req: pytest.fail("network used"))
    assert not asyncio.run(mc.refresh("claude_code"))


def test_codex_uses_its_own_command_or_newer_cache(installed, monkeypatch, tmp_path):
    out = "note\n" + json.dumps({"models": [
        {"slug": "gpt-b", "display_name": "GPT B", "priority": 2, "visibility": "list"},
        {"slug": "gpt-a", "display_name": "GPT A", "priority": 1, "visibility": "list"},
        {"slug": "internal", "priority": 0, "visibility": "hide"}]})
    monkeypatch.setattr(CLI_PROVIDERS["codex"], "_run",
                        lambda args, timeout=15: (0, out) if args[1:] == ["debug", "models"] else (1, ""))
    assert asyncio.run(mc.refresh("codex"))
    assert listed("codex") == [{"id": "default", "name": "Codex default"},
                               {"id": "gpt-a", "name": "GPT A"}, {"id": "gpt-b", "name": "GPT B"}]
    cache = tmp_path / "codex" / "models_cache.json"
    cache.write_text(json.dumps({"models": [{"slug": "gpt-c"}]}))
    import os
    os.utime(cache, (time.time() + 60, time.time() + 60))
    assert [m["id"] for m in listed("codex")] == ["default", "gpt-c"]


def test_antigravity_formats(installed, monkeypatch):
    assert mc.parse_agy("Available models:\n  gemini-3.8-flash-high\tGemini 3.8 Flash (High)\n* claude-sonnet-4-6\n") == [
        {"id": "gemini-3.8-flash-high", "name": "Gemini 3.8 Flash (High)"},
        {"id": "claude-sonnet-4-6", "name": "claude-sonnet-4-6"}]
    monkeypatch.setattr(CLI_PROVIDERS["antigravity"], "_run", lambda args, timeout=15: (1, "Please sign in"))
    assert not asyncio.run(mc.refresh("antigravity"))
    assert mc.info("antigravity")["error"] == "Please sign in"
    assert listed("antigravity")[0]["id"] == "default"
