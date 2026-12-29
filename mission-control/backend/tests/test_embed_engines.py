"""Embedding model in every common Mac engine, with keyword fallback."""
import asyncio
import json

import httpx
import pytest

from tests.test_gateway_persistence import HEADERS, client, fake  # noqa: F401
from app.knowledge import api, embed, embed_engines, ingest, store
from app.providers import splash as splash_mod
from app.providers.http_api import HttpProvider
from app.services import audit_log, connections, engine_install, engines
from app.system import setup

K = "/api/v1/knowledge"


class Mac:
    """Fake engines: Ollama 11434, oMLX 8001, LM Studio 1234, llama.cpp 8081, Splash 8000."""

    def __init__(self):
        self.down = set()
        self.ollama = {"qwen3:8b": ["completion", "tools"], "bge-m3:latest": ["embedding"],
                       "my-vectors:latest": ["embedding"]}
        self.llama_embeddings = True
        self.max_chars = None
        self.dims = 4
        self.calls = []

    def __call__(self, request):
        port, path = request.url.port, request.url.path
        if port in self.down or port not in (11434, 8001, 1234, 8081, 8000):
            raise httpx.ConnectError("refused")
        body = json.loads(request.content) if request.content else {}
        ok = lambda d: httpx.Response(200, json=d)  # noqa: E731
        if path == "/v1/embeddings":
            if port == 8000:
                return httpx.Response(404, json={"error": {"message": "not found"}})
            if port == 8081 and not self.llama_embeddings:
                return httpx.Response(501, json={"error": {"message": "This server does not support embeddings. Start it with `--embeddings`"}})
            texts = body["input"] if isinstance(body["input"], list) else [body["input"]]
            self.calls.append((port, body["model"], len(texts)))
            if self.max_chars and any(len(t) > self.max_chars for t in texts):
                return httpx.Response(500, json={"error": {"message": "input (900 tokens) is too large to process. increase the physical batch size"}})
            return ok({"data": [{"index": i, "embedding": [1.0 + t.lower().count("vlan"), 1.0, 0.5, 0.1][:self.dims]}
                                for i, t in enumerate(texts)]})
        if port == 11434:
            if path == "/api/tags":
                return ok({"models": [{"name": n} for n in self.ollama]})
            if path == "/api/show":
                return ok({"capabilities": self.ollama[body["model"]]})
            if path == "/v1/models":
                return ok({"data": [{"id": n} for n in self.ollama]})
            if path == "/api/pull":
                self.ollama[body["model"] + ":latest"] = ["embedding"]
                return httpx.Response(200, text='{"status":"success"}\n')
        if port == 8001 and path == "/v1/models":
            return ok({"data": [{"id": "Qwen3-8B-4bit", "owned_by": "omlx", "model_type": "llm"},
                                {"id": "bge-reranker-v2-m3", "owned_by": "omlx", "model_type": "reranker"},
                                {"id": "bge-m3-mlx-fp16", "owned_by": "omlx", "model_type": "embedding"}]})
        if port == 1234:
            if path == "/api/v0/models":
                return ok({"data": [{"id": "qwen3", "type": "llm"},
                                    {"id": "text-embedding-nomic-embed-text-v1.5", "type": "embeddings"}]})
            if path == "/v1/models":
                return ok({"data": [{"id": "qwen3"}, {"id": "text-embedding-nomic-embed-text-v1.5"}]})
        if port == 8081 and path == "/v1/models":
            return ok({"data": [{"id": "some.gguf", "owned_by": "llamacpp"}]})
        if port == 8000 and path == "/v1/models":
            return ok({"data": [{"id": "Qwen4-35B"}]})
        return httpx.Response(404)


@pytest.fixture
def mac(client, tmp_path, monkeypatch):  # noqa: F811
    m = Mac()
    t = httpx.MockTransport(m)
    for mod in (embed_engines, setup, engines, engine_install):
        monkeypatch.setattr(mod, "TRANSPORT", t)
    monkeypatch.setattr(HttpProvider, "transport", t)
    monkeypatch.setattr(splash_mod.splash, "client", lambda: httpx.AsyncClient(
        base_url="http://127.0.0.1:8000", transport=t), raising=False)
    monkeypatch.setattr(setup.config, "SPLASH_URL", "http://127.0.0.1:8000")
    monkeypatch.setattr(engine_install, "installed", lambda e: False)
    monkeypatch.setattr(connections, "CONNECTIONS_FILE", tmp_path / "conn.json")
    monkeypatch.setattr(connections, "node_connections", lambda: [])
    monkeypatch.setattr(store, "DB_PATH", tmp_path / "knowledge.sqlite3")
    monkeypatch.setattr(embed, "SETTINGS_FILE", tmp_path / "ks.json")
    monkeypatch.setattr(audit_log, "AUDIT_FILE", tmp_path / "audit.jsonl")
    engine_install.JOBS.clear()
    engines.jobs.clear()
    embed.reset()
    client.app.include_router(api.router)
    m.c = client
    yield m
    store.close()
    embed.reset()
    engine_install.JOBS.clear()


def add(*names):
    rows = {"ollama": ("ollama", 11434), "omlx": ("openai_compatible", 8001),
            "lmstudio": ("lmstudio", 1234), "llama": ("openai_compatible", 8081)}
    connections.save([{"id": n, "name": n, "type": rows[n][0], "local": True, "enabled": True,
                       "base_url": f"http://127.0.0.1:{rows[n][1]}/v1"} for n in names])


def listing(m):
    r = m.c.get(K + "/embedding-engines", headers=HEADERS)
    assert r.status_code == 200, r.text
    return {e["kind"]: e for e in r.json()["engines"]}


def put(m, provider, model):
    r = m.c.put(K + "/settings", headers=HEADERS, json={"provider": provider, "model": model})
    assert r.status_code == 200, r.text
    return r.json()


def test_every_engine_lists_only_its_embedding_models(mac):
    add("ollama", "omlx", "lmstudio", "llama")
    e = listing(mac)
    assert e["splash"]["status"] == "unsupported" and "no embeddings endpoint" in e["splash"]["note"]
    assert e["ollama"]["models"] == ["bge-m3:latest", "my-vectors:latest"]
    assert e["omlx"]["models"] == ["bge-m3-mlx-fp16"]
    assert e["lmstudio"]["models"] == ["text-embedding-nomic-embed-text-v1.5"]
    assert e["llamacpp"]["models"] == ["some.gguf"]
    assert e["lmstudio"]["download"]["name"] == "bge-m3" and e["ollama"]["download"] is None


@pytest.mark.parametrize("engine,model", [("ollama", "bge-m3:latest"), ("omlx", "bge-m3-mlx-fp16"),
                                          ("lmstudio", "text-embedding-nomic-embed-text-v1.5"), ("llama", "some.gguf")])
def test_each_engine_answers_through_the_settings(mac, engine, model):
    add(engine)
    assert put(mac, f"conn:{engine}", model)["test"] == {"ok": True, "dims": 4}
    assert mac.calls[-1][1] == model


def test_missing_and_unconnected_engines_are_explained(mac):
    mac.down = {1234, 8081}
    e = listing(mac)
    assert e["ollama"]["id"] is None and e["ollama"]["detected"].startswith("ollama@")
    assert e["lmstudio"]["status"] == "missing" and "Connections" in e["lmstudio"]["note"]
    assert "--embeddings" in e["llamacpp"]["command"]


def test_llamacpp_with_a_chat_model_is_not_offered(mac):
    mac.llama_embeddings = False
    add("llama")
    e = listing(mac)["llamacpp"]
    assert e["status"] == "no_model" and e["models"] == [] and e["command"]


def test_splash_says_clearly_that_it_cannot(mac):
    t = put(mac, "splash", "Qwen4-35B")["test"]
    assert t["ok"] is False and "no embeddings endpoint" in t["error"]


def test_long_texts_are_shortened_for_a_small_context(mac):
    add("llama")
    put(mac, "conn:llama", "some.gguf")
    mac.max_chars = 900
    out = asyncio.run(embed.embed(["short", "x" * 3000]))
    assert len(out) == 2 and embed.LAST["error"] is None


def test_engine_off_keeps_indexing_and_keyword_search(mac):
    add("ollama")
    put(mac, "conn:ollama", "bge-m3:latest")
    mac.down = {11434}
    c = mac.c
    cid = c.post(K + "/collections", headers=HEADERS, json={"name": "Net"}).json()["id"]
    r = c.post(f"{K}/collections/{cid}/text", headers=HEADERS, json={"title": "a.md", "text": "vlan 20 is voice"})
    assert r.status_code == 201, r.text
    r = c.post(K + "/search", headers=HEADERS, json={"query": "vlan", "collections": [cid]}).json()
    assert r["results"][0]["title"] == "a.md" and r["results"][0]["semantic"] is None
    assert "not running" in r["semantic_error"]
    d = c.get(K + "/collections", headers=HEADERS).json()
    assert d["collections"][0]["embedded"] == 0 and d["embedding_error"]


def test_changing_the_model_drops_and_rebuilds_vectors(mac):
    add("ollama", "omlx")

    async def go():
        embed.save_settings({"provider": "conn:ollama", "model": "bge-m3:latest"})
        store.ex("INSERT INTO collections (id, name, created_at, updated_at) VALUES ('n','Net','x','x')")
        await ingest.index_text("n", "text", "text:a", "a.md", "vlan 20 is voice")
        assert store.get_collection("n")["embedding_model"] == "conn:ollama:bge-m3:latest"
        # same size, other model: old vectors must not be compared with the new query
        embed.save_settings({"provider": "conn:omlx", "model": "bge-m3-mlx-fp16"})
        from app.knowledge import search
        assert (await search.search(["n"], "vlan"))[0]["semantic"] is None
        out = await embed_engines.apply(embed.settings())
        assert out["reindexing"] == 1
        await asyncio.gather(*set(ingest.JOBS.values()))
        assert store.get_collection("n")["embedding_model"] == "conn:omlx:bge-m3-mlx-fp16"
        assert (await search.search(["n"], "vlan"))[0]["semantic"] is not None
        assert (await embed_engines.apply(embed.settings()))["reindexing"] == 0
    asyncio.run(go())


def test_download_in_ollama_then_used(mac):
    mac.ollama = {"qwen3:8b": ["completion"]}
    add("ollama")
    assert listing(mac)["ollama"]["download"]["name"] == "bge-m3"

    async def go():
        job = await embed_engines.start_download("conn:ollama")
        assert job["state"] == "running"
        for _ in range(400):
            if engine_install.JOBS["ollama"]["state"] != "running":
                break
            await asyncio.sleep(0.01)
        return engine_install.JOBS["ollama"]
    job = asyncio.run(go())
    assert job["state"] == "done", job
    s = embed.settings()
    assert s["provider"] == "conn:ollama" and s["model"] == "bge-m3:latest"


def test_connecting_never_picks_an_embedding_model_for_chat(mac):
    mac.c.app.include_router(setup.router)
    mac.ollama = {"bge-m3:latest": ["embedding"], "qwen3:8b": ["completion"]}
    mac.down = {8001, 1234, 8081}
    e = listing(mac)["ollama"]
    r = mac.c.post("/api/v1/setup/connect", headers=HEADERS, json={"id": e["detected"]})
    assert r.status_code == 200 and r.json()["model"] == "qwen3:8b"


def test_names():
    for n in ("bge-m3", "nomic-embed-text", "Qwen3-Embedding-8B", "multilingual-e5-large", "all-minilm"):
        assert embed_engines.looks_like_embedding(n), n
    for n in ("qwen3:8b", "bge-reranker-v2-m3", "gemma3:12b"):
        assert not embed_engines.looks_like_embedding(n), n
