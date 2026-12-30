"""Gemini CLI was removed: settings and agents that still name it keep working."""
import asyncio
import json

import pytest

from app.agents import llm, store
from app.core import config
from app.providers import cli, retired
from app.services import policies
from app.workflows import store as wf


@pytest.fixture
def old_setup(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "DATA_DIR", tmp_path)
    monkeypatch.setattr(store, "DB_PATH", tmp_path / "agents.sqlite3")
    monkeypatch.setattr(wf, "DB_PATH", tmp_path / "workflows.sqlite3")
    monkeypatch.setattr(policies, "POLICIES_FILE", tmp_path / "policies.json")
    monkeypatch.setattr("app.services.audit_log.AUDIT_FILE", tmp_path / "audit.jsonl")
    told = []
    monkeypatch.setattr("app.workflows.notify.notify", lambda title, body="", level="info", *a: told.append((body, level)))

    def write(name, data):
        (tmp_path / name).write_text(json.dumps(data))
    write("telegram.json", {"token": "t", "engine": "gemini_cli", "allowed": [{"id": 1, "engine": "gemini_cli"}, {"id": 2, "engine": None}]})
    write("router-settings.json", {"prefer_local": True, "preferences": {"code": "gemini_cli", "chat": "splash"}})
    write("presets.json", {"deep": {"name": "Deep", "provider": "gemini_cli", "model": "gemini-2.5-pro"},
                           "fast": {"name": "Fast", "provider": "splash", "model": "m"}})
    write("chat-backups.json", {"enabled": True, "backups": [{"provider": "antigravity", "model": None},
                                                             {"provider": "gemini_cli", "model": "gemini-2.5-pro"},
                                                             {"provider": "codex", "model": "x"}]})
    write("budgets.json", [{"id": "b", "scope": "provider", "target": "gemini_cli", "limit_cost": 5, "enabled": False}])
    write("automations.json", {"automations": [{"id": "a", "do": [{"type": "ask_ai", "provider": "gemini_cli", "model": "g",
                                                                   "prompt": "explain gemini_cli"}]}]})
    store.save_agent({"id": "main", "name": "Main", "provider": "gemini_cli", "model": "gemini-2.5-pro"})
    store.save_agent({"id": "backup", "name": "Backup", "provider": "codex", "model": "x",
                      "fallbacks": [{"provider": "gemini_cli", "model": None}, {"provider": "splash", "model": None}]})
    yield tmp_path, told
    store.close()
    wf.close()


def read(folder, name):
    return json.loads((folder / name).read_text())


def test_chats_move_to_antigravity_agents_do_not(old_setup, monkeypatch):
    d, told = old_setup
    monkeypatch.setattr(cli.antigravity, "path", lambda: "/bin/agy")
    out = retired.migrate()
    assert out["replacement"] == "antigravity" and out["without_engine"] == ["Main"]
    t = read(d, "telegram.json")
    assert t["engine"] == "antigravity" and [u["engine"] for u in t["allowed"]] == ["antigravity", None] and t["token"] == "t"
    assert read(d, "router-settings.json")["preferences"] == {"code": "antigravity", "chat": "splash"}
    p = read(d, "presets.json")
    assert p["deep"]["provider"] == "antigravity" and p["deep"]["model"] is None and p["fast"]["model"] == "m"
    assert [b["provider"] for b in read(d, "chat-backups.json")["backups"]] == ["antigravity", "codex"]
    assert read(d, "budgets.json")[0]["target"] == "antigravity"      # the limit follows the engine
    step = read(d, "automations.json")["automations"][0]["do"][0]
    assert step["provider"] == "gemini_cli"      # the run explains it
    assert store.get_agent("main")["provider"] == "gemini_cli"
    assert [f["provider"] for f in store.get_agent("backup")["fallbacks"]] == ["splash"]
    assert len(told) == 1 and "Main" in told[0][0] and told[0][1] == "warning"


def test_without_antigravity_engine_is_unset_with_a_note(old_setup, monkeypatch):
    d, told = old_setup
    monkeypatch.setattr(cli.antigravity, "path", lambda: None)
    assert retired.migrate()["without_engine"] == ["Main"]
    t = read(d, "telegram.json")
    assert t["engine"] == "auto" and t["allowed"][0]["engine"] == "auto"
    assert read(d, "router-settings.json")["preferences"]["code"] == "auto"
    assert read(d, "presets.json")["deep"]["provider"] == "auto"
    assert [b["provider"] for b in read(d, "chat-backups.json")["backups"]] == ["antigravity", "codex"]
    assert [f["provider"] for f in store.get_agent("backup")["fallbacks"]] == ["splash"]
    assert "need a new engine" in told[0][0] and told[0][1] == "warning"
    with pytest.raises(llm.LLMError, match="Gemini CLI was removed"):
        asyncio.run(llm.complete({"id": "workflow:1", "provider": "gemini_cli"}, [{"role": "user", "content": "x"}], {}))


def test_agents_on_antigravity_move_to_backup_or_local(old_setup):
    _, told = old_setup
    store.save_agent({"id": "main", "provider": "splash", "model": None})
    store.save_agent({"id": "r", "name": "Research", "provider": "antigravity", "model": "gemini-x"})
    store.save_agent({"id": "s", "name": "Sys", "provider": "antigravity", "model": None,
                      "fallbacks": [{"provider": "antigravity", "model": "y"}, {"provider": "codex", "model": "x"},
                                    {"provider": "splash", "model": None}]})
    store.save_agent({"id": "c", "name": "Coder", "provider": "codex", "model": "x",
                      "fallbacks": [{"provider": "antigravity", "model": None}]})
    assert sorted(retired.move_chat_only()) == ["Research", "Sys"]
    r, s, c = (store.get_agent(x) for x in "rsc")
    assert (r["provider"], r["model"]) == ("splash", None)
    assert (s["provider"], s["model"]) == ("codex", "x") and [f["provider"] for f in s["fallbacks"]] == ["splash"]
    assert c["provider"] == "codex" and c["fallbacks"] == []
    assert len(told) == 1 and retired.move_chat_only() == [] and len(told) == 1


def test_antigravity_for_agents_is_off_unless_the_file_says_so(tmp_path, monkeypatch):
    monkeypatch.setattr(cli, "CLI_SETTINGS", tmp_path / "cli-settings.json")
    assert llm.chat_only("antigravity") and not llm.chat_only("codex")
    cli.CLI_SETTINGS.write_text('{"antigravity_for_agents": true}')
    assert not llm.chat_only("antigravity")
    assert llm.resolve("antigravity")[0] is cli.antigravity


def test_antigravity_never_runs_an_agent_step(monkeypatch):
    async def never(*a, **k):
        raise AssertionError("the CLI was started")
        yield
    monkeypatch.setattr(cli.antigravity, "stream", never)
    assert llm.problem_kind(llm.CHAT_ONLY_NOTE) is None      # must not switch it off for chats
    with pytest.raises(llm.LLMError, match="chats only"):
        asyncio.run(llm._complete({"id": "workflow:1", "provider": "antigravity"}, [{"role": "user", "content": "x"}], {}))


def test_a_block_on_gemini_cli_is_not_worked_around(monkeypatch):
    monkeypatch.setattr(cli.antigravity, "path", lambda: "/bin/agy")
    monkeypatch.setattr(policies, "load", lambda: policies.Policies(blocked_providers=["gemini_cli"]))
    assert retired.replacement() is None


def test_gemini_cli_is_not_offered():
    from app.services import router
    assert "gemini_cli" not in cli.CLI_PROVIDERS and "antigravity" in cli.CLI_PROVIDERS
    assert "gemini_cli" not in [c["id"] for c in router.explain("hi", {"splash": True})["candidates"]]
