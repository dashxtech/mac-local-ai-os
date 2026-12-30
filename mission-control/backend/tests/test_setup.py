"""First-run setup: engine detection and one-click connect."""
import httpx
import pytest

from tests.test_gateway_persistence import HEADERS, client, fake  # noqa: F401
from app.agents import store
from app.services import connections
from app.system import setup


def handler(request):
    host, port, path = request.url.host, request.url.port, request.url.path
    if host != "127.0.0.1":
        raise httpx.ConnectError("refused")
    if port == 11434:
        if path == "/api/tags":
            return httpx.Response(200, json={"models": [{"name": "qwen3:8b"}, {"name": "gemma3:12b"}]})
        if path == "/v1/models":
            return httpx.Response(200, json={"data": [{"id": "qwen3:8b"}]})
    if port == 8000:          # oMLX
        if path == "/v1/models":
            return httpx.Response(200, json={"data": [{"id": "Qwen3-30B-A3B-4bit"}]})
        if path == "/admin":
            return httpx.Response(200, text="<html><title>oMLX Admin</title></html>")
        return httpx.Response(404)
    if port == 8080:          # Open WebUI: not an engine
        return httpx.Response(200, text="<html>Open WebUI</html>")
    raise httpx.ConnectError("refused")


@pytest.fixture
def setup_client(client, tmp_path, monkeypatch):  # noqa: F811
    client.app.include_router(setup.router)
    client.app.include_router(connections.router)
    monkeypatch.setattr(setup, "TRANSPORT", httpx.MockTransport(handler))
    monkeypatch.setattr(setup, "FILE", tmp_path / "setup.json")
    monkeypatch.setattr(connections, "CONNECTIONS_FILE", tmp_path / "conn.json")
    monkeypatch.setattr(setup.config, "SPLASH_URL", "http://192.168.7.55:8000")
    before = {a["id"]: (a["provider"], a["model"]) for a in store.list_agents()}
    yield client
    for a in store.list_agents():
        if a["id"] in before:
            store.save_agent({**a, "provider": before[a["id"]][0], "model": before[a["id"]][1]})


def test_detects_engines_and_connects(setup_client):
    c = setup_client
    data = c.get("/api/v1/setup", headers=HEADERS).json()
    assert data["done"] is False and data["machine"]["memory_gb"] > 0
    kinds = {e["kind"]: e for e in data["engines"]}
    assert set(kinds) == {"ollama", "omlx"}
    assert kinds["ollama"]["models"] == ["qwen3:8b", "gemma3:12b"] and kinds["ollama"]["connected"] is None

    store.save_agent({**store.get_agent("research"), "provider": "splash"}) if store.get_agent("research") else None
    r = c.post("/api/v1/setup/connect", headers=HEADERS,
               json={"id": kinds["ollama"]["id"], "model": "gemma3:12b", "use_for_agents": True})
    assert r.status_code == 200, r.text
    out = r.json()
    assert out["provider"].startswith("conn:") and out["model"] == "gemma3:12b"
    conn = connections.load()[0]
    assert conn["type"] == "ollama" and conn["base_url"] == "http://127.0.0.1:11434/v1" and conn["local"]
    again = {e["kind"]: e for e in c.get("/api/v1/setup", headers=HEADERS).json()["engines"]}
    assert again["ollama"]["connected"] == out["provider"]
    for a in store.list_agents():
        if a.get("provider") in ("splash", out["provider"]):
            assert a["provider"] == out["provider"]
    # connecting twice does not create a second connection
    c.post("/api/v1/setup/connect", headers=HEADERS, json={"id": kinds["ollama"]["id"]})
    assert len(connections.load()) == 1
    assert c.post("/api/v1/setup/connect", headers=HEADERS, json={"id": "nothing@1"}).status_code == 404

    assert c.post("/api/v1/setup/done", headers=HEADERS).json()["done"] is True
    assert c.get("/api/v1/setup", headers=HEADERS).json()["done"] is True


def test_agents_follow_the_chosen_engine(setup_client):
    from app.agents import runtime as rt
    rt.seed_defaults()
    agents = store.list_agents()
    assert agents
    setup.set_agents_engine("conn:ollama", "qwen3:8b")
    for a in store.list_agents():
        if a["id"] != "supervisor" or a["provider"] != "claude_code":
            assert a["provider"] in ("conn:ollama", "claude_code", "codex", "antigravity")


def test_recommends_a_model_that_fits():
    assert setup.recommend(128)["model"] == "qwen4:35b-a3b"
    assert setup.recommend(32)["model"] == "muse-glimmer-1.5:30b"
    assert setup.recommend(16)["model"] == "qwen3.5:9b"
    assert setup.recommend(8)["model"] == "qwen3.5:4b"
