"""Built-in embedding model: own process, on demand, used when nothing else does the job."""
import asyncio
import json

import httpx
import pytest

from tests.test_embed_engines import K, add, listing, mac, put  # noqa: F401
from tests.test_gateway_persistence import HEADERS, client, fake  # noqa: F401
from app.knowledge import embed
from app.services import embedder, extras, voice


class Proc:
    dead = False

    def poll(self):
        return 1 if self.dead else None

    def kill(self):
        self.dead = True

    def wait(self, timeout=None):
        return 1


@pytest.fixture
def own(mac, tmp_path, monkeypatch):  # noqa: F811
    procs = []

    def handler(request):
        if not procs or procs[-1].dead:
            raise httpx.ConnectError("refused")
        if request.url.path == "/v1/models":
            return httpx.Response(200, json={"data": [{"id": "bge-m3"}]})
        n = len(json.loads(request.content)["input"])
        return httpx.Response(200, json={"data": [{"index": i, "embedding": [1.0, 0.0]} for i in range(n)]})

    def starter(folder, port):
        procs.append(Proc())
        return procs[-1]

    def download():
        d = voice.hf_folder(embedder.REPO) / "snapshots" / "abc"
        d.mkdir(parents=True)
        for f in embedder.FILES:
            (d / f).write_text("{}")

    monkeypatch.setattr(voice, "_hf_cache", lambda: tmp_path / "hub")
    monkeypatch.setattr(embedder, "STARTER", starter)
    monkeypatch.setattr(embedder, "TRANSPORT", httpx.MockTransport(handler))
    monkeypatch.setattr(embedder, "_install_sync", download)
    monkeypatch.setattr(embedder, "_state", {"proc": None, "port": None, "last_used": 0.0, "starting": None, "watch": None})
    monkeypatch.setattr(embedder, "JOB", {**embedder.JOB, "state": "idle", "error": None, "use": False})
    mac.procs, mac.download = procs, download
    return mac


async def finish():
    for _ in range(300):
        if embedder.JOB["state"] != "running":
            return embedder.JOB["state"]
        await asyncio.sleep(0.01)


def test_offered_first_and_only_ready_when_complete(own):
    e = listing(own)["builtin"]
    assert e["id"] == "builtin" and e["status"] == "no_model" and e["download"]["name"] == "bge-m3"
    d = voice.hf_folder(embedder.REPO) / "snapshots" / "half"
    d.mkdir(parents=True)
    (d / "config.json").write_text("{}")             # weights still coming
    assert listing(own)["builtin"]["status"] == "no_model"
    own.download()
    e = listing(own)["builtin"]
    assert e["status"] == "ready" and e["models"] == ["bge-m3"] and e["download"] is None


def test_download_and_use_works_with_splash_only(own):
    async def go():
        from app.knowledge import embed_engines
        job = await embed_engines.start_download("builtin")
        assert job["state"] == "running"
        assert await finish() == "done", embedder.JOB
        return await embed.embed(["a", "b"])
    assert asyncio.run(go()) == [[1.0, 0.0], [1.0, 0.0]]
    assert embed.settings()["provider"] == "builtin" and len(own.procs) == 1


@pytest.mark.parametrize("engine,after", [(None, "builtin"), ("ollama", "conn:ollama")])
def test_addon_becomes_the_default_only_when_nothing_else_is_used(own, engine, after):
    if engine:
        add(engine)
        put(own, "conn:ollama", "bge-m3:latest")

    async def go():
        await extras._start("embedder")
        return await finish()
    assert asyncio.run(go()) == "done"
    assert embed.settings()["provider"] == after


def test_starts_once_and_again_after_a_crash(own):
    own.download()
    embed.save_settings({"provider": "builtin", "model": "bge-m3"})

    async def go():
        await asyncio.gather(*[embed.embed(["x"]) for _ in range(4)])
        assert len(own.procs) == 1
        own.procs[0].dead = True
        assert await embed.embed(["x"])
        assert len(own.procs) == 2
        embedder.stop()
    asyncio.run(go())
    assert own.procs[1].dead


def test_stops_when_idle(own, monkeypatch):
    own.download()
    monkeypatch.setattr(embedder, "IDLE", 0)

    async def go():
        await embedder.ensure_running()
        await asyncio.sleep(0.05)
    asyncio.run(go())
    assert own.procs[0].dead


def test_missing_model_explains_and_remove_goes_back_to_keywords(own):
    t = put(own, "builtin", "bge-m3")["test"]
    assert t["ok"] is False and "not downloaded" in t["error"]
    own.download()
    assert put(own, "builtin", "bge-m3")["test"]["ok"]
    assert extras.remove("embedder") is True
    assert embed.settings()["provider"] == "none" and not embedder.installed()


def test_failed_download_is_reported(own, monkeypatch):
    def fail():
        raise embedder.EmbedderError("Downloading bge-m3 failed")
    monkeypatch.setattr(embedder, "_install_sync", fail)

    async def go():
        embedder.start_install(use=True)
        return await finish()
    assert asyncio.run(go()) == "failed" and "failed" in embedder.public_job()["error"]
    assert embed.settings()["provider"] == "none"


def test_not_offered_without_apple_silicon(own, monkeypatch):
    monkeypatch.setattr(embedder, "supported", lambda: False)
    e = listing(own)["builtin"]
    assert e["status"] == "unsupported" and "Apple silicon" in e["note"]
    r = own.c.post(K + "/embedding-engines/download", headers=HEADERS, json={"provider": "builtin"})
    assert r.status_code == 409
