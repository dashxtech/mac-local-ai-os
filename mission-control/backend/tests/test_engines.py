"""My Local Models for every engine: Ollama list/pull/load/unload/delete, other engines listed."""
import json
import time

import httpx
import pytest

from tests.test_gateway_persistence import HEADERS, client, fake  # noqa: F401
from app.services import connections, engines

CALLS = []


def handler(request):
    CALLS.append((request.method, request.url.port, request.url.path, request.content))
    port, path = request.url.port, request.url.path
    if port == 11434:
        if path == "/api/tags":
            return httpx.Response(200, json={"models": [
                {"name": "qwen3:14b", "size": 9_300_000_000, "details": {"parameter_size": "14.8B", "quantization_level": "Q4_K_M", "family": "qwen3"}},
                {"name": "gemma3:4b", "size": 3_300_000_000, "details": {"parameter_size": "4.3B"}}]})
        if path == "/api/ps":
            return httpx.Response(200, json={"models": [{"name": "qwen3:14b", "size_vram": 10_000_000_000}]})
        if path == "/api/pull":
            lines = [{"status": "pulling manifest"}, {"status": "downloading", "total": 100, "completed": 40},
                     {"status": "downloading", "total": 100, "completed": 100}, {"status": "success"}]
            return httpx.Response(200, text="\n".join(json.dumps(x) for x in lines))
        if path in ("/api/generate", "/api/delete"):
            return httpx.Response(200, json={})
    if port == 8000:
        if path == "/v1/models":
            return httpx.Response(200, json={"data": [{"id": "Qwen3-30B-A3B-4bit"}]})
        if path == "/admin":
            return httpx.Response(200, text="oMLX dashboard")
    raise httpx.ConnectError("refused")


@pytest.fixture
def eng(client, tmp_path, monkeypatch):  # noqa: F811
    client.app.include_router(engines.router)
    monkeypatch.setattr(engines, "TRANSPORT", httpx.MockTransport(handler))
    monkeypatch.setattr(connections, "CONNECTIONS_FILE", tmp_path / "conn.json")
    connections.save([
        {"id": "ollama", "name": "Ollama", "type": "ollama", "base_url": "http://127.0.0.1:11434/v1", "local": True, "enabled": True},
        {"id": "omlx", "name": "oMLX", "type": "openai_compatible", "base_url": "http://127.0.0.1:8000/v1", "local": True, "enabled": True},
        {"id": "cloud", "name": "Cloud", "type": "openai", "base_url": "https://api.openai.com/v1", "local": False, "enabled": True}])
    CALLS.clear()
    return client


def test_lists_models_of_every_local_engine(eng):
    data = eng.get("/api/v1/engines", headers=HEADERS).json()
    by = {e["id"]: e for e in data["engines"]}
    assert set(by) == {"conn:ollama", "conn:omlx"}          # cloud is not a local engine
    o = by["conn:ollama"]
    assert o["can_manage"] and o["reachable"]
    q = next(m for m in o["models"] if m["id"] == "qwen3:14b")
    assert q["loaded"] and q["size_gb"] == 9.3 and q["params"] == "14.8B"
    assert by["conn:omlx"]["kind"] == "omlx" and by["conn:omlx"]["models"][0]["id"] == "Qwen3-30B-A3B-4bit"


def test_ollama_pull_load_unload_delete(eng):
    r = eng.post("/api/v1/engines/conn:ollama/pull", headers=HEADERS, json={"model": "llama3.2:3b"})
    assert r.status_code == 201
    job_id = r.json()["id"]
    for _ in range(50):
        jobs = {j["id"]: j for j in eng.get("/api/v1/engines", headers=HEADERS).json()["jobs"]}
        if jobs[job_id]["status"] != "running":
            break
        time.sleep(0.05)
    assert jobs[job_id]["status"] == "done" and jobs[job_id]["completed"] == 100
    assert eng.post("/api/v1/engines/conn:ollama/unload", headers=HEADERS, json={"model": "qwen3:14b"}).status_code == 200
    assert any(c[2] == "/api/generate" and json.loads(c[3])["keep_alive"] == 0 for c in CALLS)
    assert eng.post("/api/v1/engines/conn:ollama/delete", headers=HEADERS, json={"model": "gemma3:4b"}).status_code == 200
    assert any(c[0] == "DELETE" and c[2] == "/api/delete" for c in CALLS)
    # only Ollama is managed here; bad names refused
    assert eng.post("/api/v1/engines/conn:omlx/delete", headers=HEADERS, json={"model": "x"}).status_code == 409
    assert eng.post("/api/v1/engines/conn:ollama/pull", headers=HEADERS, json={"model": "; rm -rf"}).status_code == 422
