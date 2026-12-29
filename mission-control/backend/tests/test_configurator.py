"""Settings from chat: local model maps the ask, nothing changes before an OK, history with undo."""
import asyncio
import json

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from tests.test_gateway_persistence import HEADERS
from app.services import configurator as cf, masking, router as routing, user_memory
from app.workflows import notify


@pytest.fixture(autouse=True)
def own_files(tmp_path, monkeypatch):
    monkeypatch.setattr(masking, "FILE", tmp_path / "masking.json")
    monkeypatch.setattr(routing, "SETTINGS_FILE", tmp_path / "router.json")
    monkeypatch.setattr(notify, "SETTINGS_FILE", tmp_path / "notify.json")


def test_catalog_has_safe_settings_only():
    keys = set(cf.catalog())
    assert {"masking.enabled", "memory.learn", "router.allow_cloud_auto", "notify.macos"} <= keys
    assert not any(k.startswith(("lan", "remote", "users", "vault", "connections")) for k in keys)


def test_propose_apply_and_undo():
    entry, errors = cf.propose([{"key": "memory.learn", "value": "off"}, {"key": "masking.enabled", "value": False},
                                {"key": "router.prefer_local", "value": True},   # already on: dropped
                                {"key": "lan.enabled", "value": True}], "turn off learning and masking")
    assert errors == ["unknown setting lan.enabled"]
    assert [c["key"] for c in entry["changes"]] == ["memory.learn", "masking.enabled"]
    assert entry["changes"][1]["careful"] is True and entry["status"] == "pending"
    assert user_memory.load()["settings"]["learn"] is True          # nothing changed yet
    assert cf.apply(entry["id"])["status"] == "applied"
    assert user_memory.load()["settings"]["learn"] is False and masking.load()["enabled"] is False
    assert cf.apply(entry["id"]) is None                            # once
    # changed again by hand since: undo leaves that one alone
    masking.save({"enabled": True})
    u = cf.undo(entry["id"])
    assert u["status"] == "undone" and u["skipped"] == ["Mask private data before cloud engines"]
    assert user_memory.load()["settings"]["learn"] is True


def test_reject_and_validation():
    entry, _ = cf.propose([{"key": "voice.speed", "value": 1.2}])
    assert cf.reject(entry["id"])["status"] == "rejected" and cf.apply(entry["id"]) is None
    assert cf.propose([{"key": "voice.speed", "value": 5}])[1][0].startswith("Speaking speed")
    assert cf.propose([{"key": "notify.min_level", "value": "loud"}])[0] is None


def test_detect_with_local_model():
    seen = {}

    async def judge(msgs):
        seen["catalog"] = msgs[0]["content"]
        return '<think>x</think>{"changes": [{"key": "notify.macos", "value": false}]}'
    cf.JUDGE = judge
    assert asyncio.run(cf.detect("What is the weather in Warsaw?")) is None   # not a settings ask: no model call
    assert "catalog" not in seen
    p = asyncio.run(cf.detect("wyłącz powiadomienia macOS"))
    assert p["changes"][0]["key"] == "notify.macos" and p["changes"][0]["new"] is False
    assert "notify.macos | macOS notification banners | bool | true" in seen["catalog"]

    async def nothing(msgs):
        return '{"changes": []}'
    cf.JUDGE = nothing
    assert asyncio.run(cf.detect("how do I turn off masking?")) is None


def test_api():
    app = FastAPI()
    app.include_router(cf.router)
    with TestClient(app, base_url="http://127.0.0.1:8090", client=("127.0.0.1", 5000)) as c:
        r = c.post("/api/v1/configurator/propose", headers=HEADERS, json={"changes": [{"key": "memory.episodes", "value": False}]})
        assert r.status_code == 200
        cid = r.json()["id"]
        o = c.get("/api/v1/configurator", headers=HEADERS).json()
        assert o["pending"][0]["id"] == cid and any(s["key"] == "memory.episodes" and s["value"] is True for s in o["settings"])
        assert c.post(f"/api/v1/configurator/{cid}/apply", headers=HEADERS).json()["status"] == "applied"
        assert user_memory.load()["settings"]["episodes"] is False
        assert c.post(f"/api/v1/configurator/{cid}/undo", headers=HEADERS).json()["status"] == "undone"
        assert user_memory.load()["settings"]["episodes"] is True
        assert c.post(f"/api/v1/configurator/{cid}/undo", headers=HEADERS).status_code == 409
        assert c.post("/api/v1/configurator/propose", headers=HEADERS,
                      json={"changes": [{"key": "memory.episodes", "value": True}]}).status_code == 422
