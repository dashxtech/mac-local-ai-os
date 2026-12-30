"""API for other apps: OpenAI / Anthropic / Ollama compatible endpoints."""
import json

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from tests.test_gateway_persistence import HEADERS, fake  # noqa: F401
from app.services import compat_api


@pytest.fixture
def api(tmp_path, monkeypatch, fake):  # noqa: F811
    monkeypatch.setattr(compat_api, "FILE", tmp_path / "compat.json")

    async def engines():
        return [{"id": "splash", "name": "Splash", "available": True}]
    monkeypatch.setattr(compat_api, "engine_ids", engines)
    app = FastAPI()
    app.include_router(compat_api.router)
    app.include_router(compat_api.api)
    app.add_exception_handler(compat_api.CompatError, compat_api.error_handler)
    with TestClient(app, base_url="http://127.0.0.1:8090", client=("127.0.0.1", 5000)) as c:
        yield c


def key_for(c):
    c.put("/api/v1/compat-api/settings", headers=HEADERS, json={"enabled": True, "default_engine": "splash"})
    r = c.post("/api/v1/compat-api/keys", headers=HEADERS, json={"name": "Cursor"})
    k = r.json()["new_key"]
    assert k.startswith("laios_") and k not in json.dumps(r.json()["keys"])
    assert k not in compat_api.FILE.read_text()
    return {"Authorization": f"Bearer {k}"}


def test_off_and_keys(api):
    r = api.get("/v1/models")
    assert r.status_code == 403 and "off" in r.json()["error"]["message"]
    auth = key_for(api)
    assert api.get("/v1/models").status_code == 401
    assert api.get("/v1/models", headers={"Authorization": "Bearer laios_wrong"}).status_code == 401
    ids = [m["id"] for m in api.get("/v1/models", headers=auth).json()["data"]]
    assert ids == ["auto", "splash"]
    assert api.get("/api/tags").json() == {"error": "Missing API key (Authorization: Bearer laios_...)"}
    # apps on this Mac without a key, never a web page
    api.put("/api/v1/compat-api/settings", headers=HEADERS, json={"local_without_key": True})
    assert api.get("/api/tags").status_code == 200
    assert api.get("/api/tags", headers={"Origin": "https://evil.example"}).status_code == 401
    assert api.get("/v1/models", headers={"x-laios-remote": "1", **auth}).status_code == 403
    kid = api.get("/api/v1/compat-api", headers=HEADERS).json()["keys"][0]["id"]
    api.delete(f"/api/v1/compat-api/keys/{kid}", headers=HEADERS)
    assert api.get("/v1/models", headers=auth).status_code == 401


def test_openai(api, fake):  # noqa: F811
    auth = key_for(api)
    r = api.post("/v1/chat/completions", headers=auth, json={
        "model": "gpt-4o", "messages": [{"role": "system", "content": "Be brief"},
                                        {"role": "user", "content": [{"type": "text", "text": "Hi"}]}]})
    assert r.status_code == 200, r.text
    assert r.json()["choices"][0]["message"]["content"] == "Hello world"
    sent = fake.requests[-1]
    assert sent["messages"][-1]["content"] == "Hi" and any("Be brief" in m["content"] for m in sent["messages"])
    r = api.post("/v1/chat/completions", headers=auth, json={
        "model": "splash", "stream": True, "messages": [{"role": "user", "content": "Hi"}]})
    chunks = [json.loads(ln[6:]) for ln in r.text.splitlines() if ln.startswith("data: {")]
    assert "".join(c["choices"][0]["delta"].get("content", "") for c in chunks) == "Hello world"
    assert r.text.rstrip().endswith("data: [DONE]")


def test_anthropic_and_ollama(api, fake):  # noqa: F811
    auth = key_for(api)
    r = api.post("/v1/messages", headers={"x-api-key": auth["Authorization"][7:]}, json={
        "model": "claude-sonnet-5-5", "max_tokens": 100, "system": "Be brief",
        "messages": [{"role": "user", "content": "Hi"}]})
    assert r.json()["content"][0]["text"] == "Hello world" and r.json()["stop_reason"] == "end_turn"
    r = api.post("/v1/messages", headers=auth, json={"model": "x", "max_tokens": 50, "stream": True,
                                                     "messages": [{"role": "user", "content": "Hi"}]})
    assert "event: message_start" in r.text and "text_delta" in r.text and "event: message_stop" in r.text
    r = api.post("/api/chat", headers=auth, json={"model": "splash", "messages": [{"role": "user", "content": "Hi"}]})
    lines = [json.loads(x) for x in r.text.splitlines()]
    assert "".join(x["message"]["content"] for x in lines) == "Hello world" and lines[-1]["done"]
    r = api.post("/api/generate", headers=auth, json={"model": "auto", "prompt": "Hi", "stream": False})
    assert r.json()["response"] == "Hello world"
    r = api.post("/v1/messages", headers=auth, json={"messages": [{"role": "assistant", "content": "x"}]})
    assert r.status_code == 400 and r.json()["type"] == "error"


def test_subscription_clis_are_not_offered(api, fake, monkeypatch):  # noqa: F811
    from app.providers import cli
    from app.services import ai_gateway as gw
    auth = key_for(api)
    msg = [{"role": "user", "content": "Write a big program. " * 5}]
    for engine in ("claude_code", "codex", "antigravity", "grok"):
        r = api.post("/v1/chat/completions", headers=auth, json={"model": engine, "messages": msg})
        assert r.status_code == 403, r.text
        assert api.put("/api/v1/compat-api/settings", headers=HEADERS,
                       json={"default_engine": engine}).status_code == 422
    # an older version saved one as the default
    compat_api.save({**compat_api.load(), "default_engine": "codex"})
    assert compat_api.load()["default_engine"] == "auto"
    # Auto and its backups leave them out too, chats inside the app keep them
    for p in cli.CLI_PROVIDERS.values():
        monkeypatch.setattr(p, "available", lambda: True)
    import asyncio
    inside, for_app = (asyncio.run(gw.availability(x))[0] for x in (False, True))
    assert inside["codex"] and not any(for_app[p] for p in cli.CLI_PROVIDERS)


def test_gateway_refuses_subscription_cli_for_other_apps():
    import asyncio

    from fastapi import HTTPException
    from app.services import ai_gateway as gw
    body = gw.ChatRequest(provider="claude_code", for_app=True, messages=[{"role": "user", "content": "x"}])
    with pytest.raises(HTTPException) as e:
        asyncio.run(gw.chat(body))
    assert e.value.status_code == 403
