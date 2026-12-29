"""Live web answers: backup search API chain, query rewrite by the local model, Talk limits."""
import asyncio
import json

from tests.test_gateway_persistence import HEADERS, client, fake  # noqa: F401  (first: sets the test data dir)
import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.agents import intel, search_api
from app.services import live
from tests.test_intel import search_file  # noqa: F401

BRAVE = {"web": {"results": [{"title": "Weather <b>Dublin</b>", "url": "https://example.com/wx",
                              "description": "Sunny, 5&deg;C"}, {"title": "bad", "url": "ftp://x"}]}}
TAVILY = {"results": [{"title": "News", "url": "https://example.com/n", "content": "Long excerpt"}]}
DDG = '<a class="result__a" href="https://duck.example/x">Duck</a>'


@pytest.fixture
def keys(monkeypatch):
    saved = {}
    monkeypatch.setattr(intel, "KEY", lambda api: saved.get(api))
    return saved


def transport(monkeypatch, searx=None, brave=200, seen=None):
    def h(req):
        if seen is not None:
            seen.append(req)
        if req.url.host == "searx.local":
            return httpx.Response(200, json={"results": []}) if searx is None else searx
        if req.url.host == "api.search.brave.com":
            return httpx.Response(brave, json=BRAVE)
        if req.url.host == "api.tavily.com":
            return httpx.Response(200, json=TAVILY)
        return httpx.Response(200, text=DDG)
    monkeypatch.setattr(intel, "TRANSPORT", httpx.MockTransport(h))


def test_empty_searxng_goes_to_backup_api(search_file, keys, monkeypatch):  # noqa: F811
    seen = []
    transport(monkeypatch, seen=seen)
    keys["brave"] = "brave-key-123456"
    intel.save_search_settings({"provider": "auto", "searxng_url": "http://searx.local", "backup_api": "brave"})
    r = asyncio.run(intel.search("weather dublin"))
    assert r["provider"] == "brave" and "SearXNG failed" in r["fallback"]
    assert r["results"] == [{"title": "Weather Dublin", "url": "https://example.com/wx", "snippet": "Sunny, 5°C"}]
    brave_req = [q for q in seen if q.url.host == "api.search.brave.com"][0]
    assert brave_req.headers["X-Subscription-Token"] == "brave-key-123456"
    assert "[Results from Brave Search API" in intel.format_search(r)


def test_backup_api_errors_and_modes(search_file, keys, monkeypatch):  # noqa: F811
    transport(monkeypatch, brave=401)
    keys["brave"] = "brave-key-123456"
    intel.save_search_settings({"provider": "auto", "searxng_url": "http://searx.local", "backup_api": "brave"})
    r = asyncio.run(intel.search("x"))
    assert r["provider"] == "duckduckgo" and "did not accept the API key" in r["fallback"]
    # No key saved: straight to DuckDuckGo.
    keys.clear()
    assert asyncio.run(intel.search("x"))["provider"] == "duckduckgo"
    # "DuckDuckGo only" never uses the paid API.
    keys["brave"] = "brave-key-123456"
    intel.save_search_settings({"provider": "duckduckgo", "backup_api": "brave"})
    assert asyncio.run(intel.search("x"))["provider"] == "duckduckgo"
    # Tavily parses its own format.
    keys["tavily"] = "tvly-key-1234567"
    intel.save_search_settings({"provider": "auto", "backup_api": "tavily"})
    r = asyncio.run(intel.search("x"))
    assert r["provider"] == "tavily" and r["results"][0]["snippet"] == "Long excerpt"


def test_key_endpoints(search_file, keys, monkeypatch, tmp_path):  # noqa: F811
    from app.services import audit_log
    monkeypatch.setattr(audit_log, "record", lambda *a, **k: None)
    app = FastAPI()
    app.include_router(search_api.router)
    client = TestClient(app, base_url="http://127.0.0.1:8090", client=("127.0.0.1", 50000))
    transport(monkeypatch)
    calls = []

    async def fake_brave(query, limit=8, key=None):
        calls.append(key)
        if key == "wrong-key-123456":
            raise intel.IntelError("Brave Search did not accept the API key")
        return [{"title": "t", "url": "https://e.com", "snippet": ""}]
    monkeypatch.setitem(intel.API_SEARCH, "brave", fake_brave)
    bad = client.put("/api/v1/security/search/key/brave", headers=HEADERS, json={"key": "wrong-key-123456"})
    assert bad.status_code == 422 and "did not accept" in bad.json()["detail"]
    assert client.put("/api/v1/security/search/key/nope", headers=HEADERS, json={"key": "abcdefghijk"}).status_code == 404
    ok = client.put("/api/v1/security/search/key/brave", headers=HEADERS, json={"key": "good-key-123456"})
    assert ok.status_code == 200 and ok.json()["tested"] == 1 and ok.json()["backup_api"] == "brave"
    assert calls == ["wrong-key-123456", "good-key-123456"]
    keys["brave"] = "good-key-123456"  # KEY hook: the endpoint skips the Keychain in tests
    view = client.get("/api/v1/security/search", headers=HEADERS).json()
    assert view["keys"] == {"brave": True, "tavily": False} and "good-key" not in json.dumps(view)
    assert client.delete("/api/v1/security/search/key/brave", headers=HEADERS).json()["backup_api"] == "none"


def test_rewrite_query_uses_local_model():
    async def judge(msgs):
        assert "Question: podaj mi prosze pogode dla Dublin OH" in msgs[1]["content"]
        return '{"query": "weather Dublin Ohio today"}'
    assert asyncio.run(live.rewrite_query("podaj mi prosze pogode dla Dublin OH", judge)) == \
        "weather Dublin Ohio today"

    async def junk(msgs):
        return "no json here"
    assert asyncio.run(live.rewrite_query("x y z", junk)) is None

    async def leaky(msgs):
        return '{"query": "password=hunter2hunter2 sk-abcdefghijklmnopqrstuvwxyz"}'
    assert asyncio.run(live.rewrite_query("x", leaky)) is None


def test_research_rewrites_and_brief_reads_fewer_pages(monkeypatch):
    queries, read = [], []

    async def fake_search(q, limit=8, settings=None):
        queries.append(q)
        return {"provider": "searxng", "fallback": None, "results": [
            {"title": f"r{i}", "url": f"https://example.com/{i}", "snippet": "s"} for i in range(6)]}
    monkeypatch.setattr(intel, "search", fake_search)

    async def page(url, chars=None):
        read.append((url, chars))
        return "text"
    monkeypatch.setattr(live, "_page", page)

    async def judge(msgs):
        if msgs[0]["content"] == live.REWRITE_SYSTEM:
            return '{"query": "latest news Poland election"}'
        return '{"answered": true}'
    hits, pages, info = asyncio.run(live.research("co sie dzieje z wyborami w Polsce?", judge=judge, brief=True))
    assert queries[0] == "latest news Poland election"
    assert any(s["kind"] == "query" and "Poland election" in s["text"] for s in info["steps"])
    assert len(read) == live.BRIEF["pages"] and all(c == live.BRIEF["page_chars"] for _, c in read)
    read.clear()
    asyncio.run(live.research("co sie dzieje z wyborami w Polsce?", judge=judge))
    assert len(read) == min(3, live.PAGES) and all(c == live.PAGE_CHARS for _, c in read)


def test_voice_chat_asks_for_brief_research(client, fake, monkeypatch):  # noqa: F811
    seen = {}

    async def fake_ctx(question, first=1, judge=None, on_step=None, brief=False, earlier=None):
        seen["brief"] = brief
        return None, [], {"query": question, "provider": "searxng", "results": 0, "steps": []}
    monkeypatch.setattr(live, "web_context", fake_ctx)
    for voice in (True, False):
        with client.stream("POST", "/api/v1/ai/chat", headers=HEADERS, json={
                "provider": "auto", "voice": voice, "stream": True,
                "messages": [{"role": "user", "content": "what is the weather today?"}]}) as resp:
            "".join(resp.iter_text())
        assert seen.get("brief") is voice
