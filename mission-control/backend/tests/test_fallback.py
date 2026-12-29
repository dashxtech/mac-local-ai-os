"""Backup engines per agent: tried in order when the main engine fails."""
import asyncio
import json

import pytest

from tests.test_agents import agents, Script  # noqa: F401
from tests.test_gateway_persistence import HEADERS, client, fake  # noqa: F401
from app.agents import llm


@pytest.fixture
def fake_engines(monkeypatch, tmp_path):
    from app.services import audit_log
    from app.usage import budgets, ledger
    monkeypatch.setattr(audit_log, "AUDIT_FILE", tmp_path / "audit.jsonl")
    monkeypatch.setattr(budgets, "check", lambda **k: None)
    monkeypatch.setattr(ledger, "record", lambda *a, **k: None)
    tried = []

    async def _complete(agent, messages, meta, ctx=None):
        tried.append((agent["provider"], agent["model"]))
        if agent["provider"] in ("conn:down", "conn:also-down"):
            raise llm.LLMError(f"{agent['provider']} is not available")
        if agent["provider"] == "conn:crash":
            raise ConnectionError("connection refused")
        meta.update(model=agent["model"] or "default", local=True)
        return f"answer from {agent['provider']}", {"prompt_tokens": 1}, 0.0
    monkeypatch.setattr(llm, "_complete", _complete)
    return tried


def test_chain_dedupes_and_limits():
    a = {"provider": "splash", "model": None, "fallbacks": [
        {"provider": "splash"}, {"provider": "conn:ollama", "model": "qwen3:8b"},
        {"provider": "conn:ollama", "model": "qwen3:8b"}, {"bad": 1}]}
    assert llm.chain(a) == [{"provider": "splash", "model": None},
                            {"provider": "conn:ollama", "model": "qwen3:8b"}]


def test_main_engine_used_when_up(fake_engines):
    ctx = {}
    text, _, _ = asyncio.run(llm.complete({"id": "a", "provider": "conn:ollama", "fallbacks": [
        {"provider": "claude_code"}]}, [{"role": "user", "content": "hi"}], ctx))
    assert text == "answer from conn:ollama" and "fallback_used" not in ctx
    assert fake_engines == [("conn:ollama", None)]


def test_falls_back_in_order(fake_engines):
    ctx = {}
    agent = {"id": "a", "provider": "conn:down", "model": "big", "fallbacks": [
        {"provider": "conn:crash"}, {"provider": "conn:ollama", "model": "qwen3:8b"}]}
    text, _, _ = asyncio.run(llm.complete(agent, [{"role": "user", "content": "hi"}], ctx))
    assert text == "answer from conn:ollama"
    assert fake_engines == [("conn:down", "big"), ("conn:crash", None), ("conn:ollama", "qwen3:8b")]
    used = ctx["fallback_used"]
    assert used["provider"] == "conn:ollama" and len(used["failed"]) == 2
    assert "not available" in used["failed"][0] and "connection refused" in used["failed"][1]


def test_all_fail(fake_engines):
    agent = {"id": "a", "provider": "conn:down", "fallbacks": [{"provider": "conn:also-down"}]}
    with pytest.raises(llm.LLMError, match="All engines failed"):
        asyncio.run(llm.complete(agent, [{"role": "user", "content": "hi"}], {}))


def test_without_backups_error_is_unchanged(fake_engines, monkeypatch):
    monkeypatch.setattr(llm, "_is_local", lambda pid: True)
    with pytest.raises(llm.LLMError, match="^conn:down is not available$"):
        asyncio.run(llm.complete({"id": "a", "provider": "conn:down"}, [{"role": "user", "content": "x"}], {}))
    with pytest.raises(llm.LLMError, match="conn:crash: connection refused"):
        asyncio.run(llm.complete({"id": "a", "provider": "conn:crash"}, [{"role": "user", "content": "x"}], {}))


def test_cloud_agent_without_backups_falls_back_to_local(fake_engines, monkeypatch):
    monkeypatch.setattr(llm, "_is_local", lambda pid: pid in ("splash", "conn:ollama"))
    monkeypatch.setattr(llm, "local_default", lambda: "conn:ollama")

    async def _complete(agent, messages, meta, ctx=None):
        fake_engines.append(agent["provider"])
        if agent["provider"] == "antigravity":
            raise RuntimeError("This client is no longer supported")
        meta.update(model="m", local=True)
        return "local answer", {}, 0.0
    monkeypatch.setattr(llm, "_complete", _complete)
    ctx = {}
    text, _, _ = asyncio.run(llm.complete({"id": "research", "provider": "antigravity"}, [{"role": "user", "content": "x"}], ctx))
    assert text == "local answer" and ctx["fallback_used"]["provider"] == "conn:ollama"
    assert "no longer supported" in ctx["fallback_used"]["failed"][0]


def test_api_keeps_and_clears_backups(agents):  # noqa: F811
    c, *_ = agents
    body = {"name": "Fallback tester", "provider": "splash", "tools": [],
            "fallbacks": [{"provider": "conn:ollama", "model": "qwen3:8b"}, {"provider": "claude_code"}]}
    r = c.post("/api/v1/agents", headers=HEADERS, json=body)
    assert r.status_code == 201, r.text
    aid = r.json()["id"]
    full = c.get(f"/api/v1/agents/{aid}", headers=HEADERS).json()
    assert full["fallbacks"] == [{"provider": "conn:ollama", "model": "qwen3:8b"}, {"provider": "claude_code", "model": None}]
    # An edit form that does not know about backups keeps them.
    upd = {k: v for k, v in body.items() if k != "fallbacks"}
    assert c.put(f"/api/v1/agents/{aid}", headers=HEADERS, json={**upd, "role": "x"}).status_code == 200
    assert len(c.get(f"/api/v1/agents/{aid}", headers=HEADERS).json()["fallbacks"]) == 2
    assert c.put(f"/api/v1/agents/{aid}", headers=HEADERS, json={**upd, "fallbacks": []}).status_code == 200
    assert c.get(f"/api/v1/agents/{aid}", headers=HEADERS).json()["fallbacks"] == []
    bad = {**upd, "fallbacks": [{"provider": "rm -rf"}]}
    assert c.put(f"/api/v1/agents/{aid}", headers=HEADERS, json=bad).status_code == 422


@pytest.fixture(autouse=True)
def _no_out_engines():
    llm.OUT.clear()
    yield
    llm.OUT.clear()


@pytest.mark.parametrize("text,kind", [
    ("Claude AI usage limit reached|1797840000", "limit"),
    ("You've hit your usage limit. Upgrade to Pro or try again at 8:05 PM.", "limit"),
    ("Error: 429 Too Many Requests", "limit"),
    ("Invalid API key · Please run /login", "subscription"),
    ("Not logged in. Run codex login", "subscription"),
    ("Your subscription has expired", "subscription"),
    ("connection refused", None),
    ("Budget 'Monthly' is used up for this month", None),
])
def test_problem_kind(text, kind):
    assert llm.problem_kind(text) == kind


def test_subscription_limit_moves_task_to_next_model_and_remembers(fake_engines, monkeypatch):
    calls = []

    async def _complete(agent, messages, meta, ctx=None):
        calls.append(agent["provider"])
        if agent["provider"] == "claude_code":
            raise llm.LLMError("Claude AI usage limit reached")
        meta.update(model=agent["model"] or "m", local=False)
        return f"answer from {agent['provider']}", {}, 0.0
    monkeypatch.setattr(llm, "_complete", _complete)
    agent = {"id": "sup", "provider": "claude_code", "model": "claude-opus-5-5",
             "fallbacks": [{"provider": "codex", "model": "gpt-5.5"}, {"provider": "conn:ollama"}]}
    ctx = {}
    text, _, _ = asyncio.run(llm.complete(agent, [{"role": "user", "content": "x"}], ctx))
    assert text == "answer from codex" and calls == ["claude_code", "codex"]
    used = ctx["fallback_used"]
    assert used["kind"] == "limit" and used["label"] == "OpenAI Codex / gpt-5.5"
    assert used["main"] == "Claude Code / claude-opus-5-5"
    assert llm.is_out("claude_code")["kind"] == "limit"

    # next step: the used-up engine is skipped, no second wait for the same refusal
    ctx = {}
    text, _, _ = asyncio.run(llm.complete(agent, [{"role": "user", "content": "x"}], ctx))
    assert text == "answer from codex" and calls[2:] == ["codex"]
    assert "skipped" in ctx["fallback_used"]["failed"][0] and ctx["fallback_used"]["kind"] == "limit"

    # after the pause the main engine is tried again and takes the task back
    llm.OUT["claude_code"]["until"] = 0
    monkeypatch.setattr(llm, "_complete", _ok)
    ctx = {}
    text, _, _ = asyncio.run(llm.complete(agent, [{"role": "user", "content": "x"}], ctx))
    assert text == "ok claude_code" and "fallback_used" not in ctx and ctx["engine_used"]["main"]
    assert llm.is_out("claude_code") is None


async def _ok(agent, messages, meta, ctx=None):
    meta.update(model="m", local=False)
    return f"ok {agent['provider']}", {}, 0.0


def test_out_engines_still_tried_when_nothing_else_left(fake_engines, monkeypatch):
    llm.mark_out("claude_code", "limit", "usage limit")
    monkeypatch.setattr(llm, "_complete", _ok)
    agent = {"id": "a", "provider": "claude_code", "fallbacks": [{"provider": "claude_code"}]}
    text, _, _ = asyncio.run(llm.complete(agent, [{"role": "user", "content": "x"}], {}))
    assert text == "ok claude_code"


def test_run_log_says_once_which_model_took_over(agents, monkeypatch):  # noqa: F811
    from tests.test_agents import run, submit, task
    from app.agents import runtime as rt
    c, script, runtime, _ = agents
    replies = [{"tool": "list_files", "args": {}}, {"tool": "list_files", "args": {}},
               {"tool": "list_files", "args": {}}, {"final": "done"}]
    n = {"i": 0}

    async def complete(agent, messages, ctx=None):
        i = n["i"]
        n["i"] += 1
        main = i == 2  # step 3: main engine is back
        ctx["engine_used"] = {"label": "Claude Code" if main else "OpenAI Codex", "main": main}
        if not main:
            ctx["fallback_used"] = {"provider": "codex", "model": None, "label": "OpenAI Codex",
                                    "main": "Claude Code", "kind": "limit",
                                    "failed": ["Claude Code: usage limit reached"]}
        return json.dumps(replies[i]), {"prompt_tokens": 1, "completion_tokens": 1}, 0.0
    monkeypatch.setattr(rt, "complete", complete)
    tid = submit(c, "developer", "List files")
    run(runtime)
    steps = task(c, tid)["steps_log"]
    kinds = [s["kind"] for s in steps if s["kind"] in ("fallback", "engine_back")]
    assert kinds == ["fallback", "engine_back", "fallback"]
    first = next(s for s in steps if s["kind"] == "fallback")["content"]
    assert first["label"] == "OpenAI Codex" and first["problem"] == "limit" and first["main"] == "Claude Code"
