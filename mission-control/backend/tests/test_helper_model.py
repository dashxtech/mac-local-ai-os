"""Helper model: a small local model takes background work so the main model only chats."""
import asyncio
import json

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from tests.test_gateway_persistence import HEADERS  # noqa: F401
from app.services import ai_gateway, helper_model as hm


class FakeProc:
    def __init__(self):
        self.killed = False
        self.pid = 999999

    def poll(self):
        return 0 if self.killed else None

    def kill(self):
        self.killed = True


@pytest.fixture
def helper(tmp_path, monkeypatch):
    calls = []
    procs = []

    async def fetch(path, payload=None):
        calls.append((path, payload))
        if path == "/v1/models":
            return {"data": [{"id": "x"}]}
        return {"choices": [{"message": {"content": "<think>hmm</think>" + json.dumps({"ok": True})}}]}

    def starter(repo):
        procs.append(FakeProc())
        return procs[-1]

    monkeypatch.setattr(hm, "SETTINGS", tmp_path / "helper-model.json")
    monkeypatch.setattr(hm, "FETCH", fetch)
    monkeypatch.setattr(hm, "STARTER", starter)
    monkeypatch.setattr(hm, "_state", {"proc": None, "repo": None, "last_used": 0.0, "starting": None, "watch": None})
    monkeypatch.setattr(hm, "_lock", asyncio.Lock())
    return {"calls": calls, "procs": procs}


def test_off_until_installed_and_enabled(helper):
    assert hm.settings()["enabled"] is False
    assert asyncio.run(hm.judge(wait=True)) is None
    hm.save_settings({"enabled": True})                 # no model downloaded yet
    assert asyncio.run(hm.judge(wait=True)) is None and helper["procs"] == []


def test_background_work_goes_to_the_helper(helper):
    hm.save_settings({"enabled": True, "model": "qwen3-4b", "repo": hm.CATALOG["qwen3-4b"]["repos"][0]})

    async def scenario():
        judge, release = await ai_gateway.research_judge(None, None, False, background=True)
        out = await judge([{"role": "system", "content": "s"}, {"role": "user", "content": "u"}])
        release()
        return out
    assert asyncio.run(scenario()) == '{"ok": true}'          # <think> removed
    assert len(helper["procs"]) == 1
    sent = [p for path, p in helper["calls"] if path == "/v1/chat/completions"][0]
    assert sent["model"].endswith("4bit") and sent["temperature"] == 0
    # the main engine was never taken
    assert not ai_gateway.management.operation_lock.locked() and ai_gateway.lock_owner is None


def test_chat_time_use_never_waits_for_a_start(helper, monkeypatch):
    hm.save_settings({"enabled": True, "model": "qwen3-4b", "repo": hm.CATALOG["qwen3-4b"]["repos"][0]})

    async def scenario():
        first = await hm.judge(wait=False)                  # not up yet: start kicked off, None now
        await asyncio.sleep(0.05)
        second = await hm.judge(wait=False)                 # now it is up
        return first, second
    first, second = asyncio.run(scenario())
    assert first is None and second is not None


def test_small_model_skips_thinking_and_idle_stop(helper, monkeypatch):
    hm.save_settings({"enabled": True, "model": "qwen3-1.7b", "repo": hm.CATALOG["qwen3-1.7b"]["repos"][0]})
    monkeypatch.setattr(hm, "HELPER_IDLE", 0)

    async def scenario():
        await hm.complete([{"role": "system", "content": "Be brief."}, {"role": "user", "content": "hi"}]) \
            if await hm.ensure_running() else None
        await asyncio.sleep(0.05)
    asyncio.run(scenario())
    sent = [p for path, p in helper["calls"] if path == "/v1/chat/completions"][0]
    assert sent["messages"][0]["content"].endswith("/no_think")
    hm._state["last_used"] = 0
    hm.stop()
    assert helper["procs"][0].killed


def test_api(helper):
    app = FastAPI()
    app.include_router(hm.router)
    c = TestClient(app, base_url="http://127.0.0.1:8090", client=("127.0.0.1", 5000))
    r = c.get("/api/v1/helper-model", headers=HEADERS).json()
    assert r["enabled"] is False and r["installed"] is False and {m["id"] for m in r["catalog"]} == set(hm.CATALOG)
    assert c.post("/api/v1/helper-model/test", headers=HEADERS).status_code == 409
    hm.save_settings({"repo": hm.CATALOG[r["model"]]["repos"][0]})
    r = c.put("/api/v1/helper-model", headers=HEADERS, json={"enabled": True, "model": r["model"]}).json()
    assert r["enabled"] and r["installed"]
    t = c.post("/api/v1/helper-model/test", headers=HEADERS).json()
    assert t["test"]["answer"] == '{"ok": true}' and t["running"]
    # switching model needs a new download
    other = next(k for k in hm.CATALOG if k != r["model"])
    r = c.put("/api/v1/helper-model", headers=HEADERS, json={"enabled": True, "model": other}).json()
    assert r["installed"] is False and r["running"] is False
