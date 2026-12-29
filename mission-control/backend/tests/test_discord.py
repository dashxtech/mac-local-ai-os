"""Discord bot: DMs only, allowlist, pairing, commands, gateway session, API."""
import asyncio
import json
import time

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from tests.test_gateway_persistence import HEADERS, client, fake  # noqa: F401
from app.services import discord as dc

TOKEN = "MTA" + "x" * 23 + ".GabcDe." + "y" * 38


@pytest.fixture
def bot(tmp_path, monkeypatch):
    monkeypatch.setattr(dc, "SETTINGS_FILE", tmp_path / "discord.json")
    monkeypatch.setattr(dc, "TOKEN", TOKEN)
    sent = []

    def handler(request):
        path = request.url.path
        body = json.loads(request.content or b"{}")
        sent.append((request.method, path, body, request.headers.get("authorization")))
        if path.endswith("/users/@me"):
            return httpx.Response(200, json={"id": "4242424242", "username": "mac_bot", "bot": True})
        if path.endswith("/users/@me/channels"):
            return httpx.Response(200, json={"id": "dm-" + body["recipient_id"]})
        if path.endswith("/gateway/bot"):
            return httpx.Response(200, json={"url": "wss://gateway.example"})
        if path.endswith("/typing"):
            return httpx.Response(204)
        return httpx.Response(200, json={"id": "m1"})
    monkeypatch.setattr(dc, "transport", httpx.MockTransport(handler))
    dc._refused_at.clear()
    dc._user_locks.clear()
    b = type("Bot", (), {})()
    b.sent = sent
    b.texts = lambda: [body.get("content", "") for m, p, body, _ in sent if p.endswith("/messages")]
    return b


def dm(uid, text, **extra):
    return {"id": "1", "channel_id": f"ch{uid}", "content": text,
            "author": {"id": str(uid), "username": "marek", "global_name": "Marek"}, **extra}


def test_stranger_refused_servers_ignored(bot):
    asyncio.run(dc.handle(dm(1234567, "hej")))
    assert "private" in bot.texts()[-1] and "1234567" in bot.texts()[-1]
    assert dc.settings()["requests"][0]["id"] == "1234567"
    asyncio.run(dc.handle(dm(1234567, "again")))
    assert len(bot.texts()) == 1
    asyncio.run(dc.handle(dm(1234567, "hi", guild_id="99")))       # server messages: ignored
    asyncio.run(dc.handle({**dm(7654321, "hi"), "author": {"id": "7654321", "bot": True}}))
    assert len(bot.texts()) == 1


def test_pairing_chat_and_commands(bot, monkeypatch):
    dc.change(bot={"id": "4242424242", "username": "mac_bot"}, enabled=True,
              pairing={"code": "12345678", "expires": time.time() + 60})
    asyncio.run(dc.handle(dm(5555555, "pair 00000000")))
    assert not dc.settings()["allowed"]
    asyncio.run(dc.handle(dm(5555555, "pair 12345678")))
    s = dc.settings()
    assert s["allowed"][0]["id"] == "5555555" and s["allowed"][0]["channel"] == "ch5555555" and s["pairing"] is None
    seen = {}

    async def fake_answer(user, text, engine, masking):
        seen.update(text=text, engine=engine, masking=masking)
        await asyncio.sleep(0.05)
        return "**Jutro** słońce. " + "x" * 2500
    monkeypatch.setattr(dc, "answer", fake_answer)
    asyncio.run(dc.handle(dm(5555555, "Jaka jutro pogoda?")))
    assert seen == {"text": "Jaka jutro pogoda?", "engine": "auto", "masking": "default"}
    assert all(len(t) <= 2000 for t in bot.texts()) and bot.texts()[-2].startswith("**Jutro**")
    assert any(p.endswith("/typing") for _, p, _, _ in bot.sent)
    assert all(a == f"Bot {TOKEN}" for *_, a in bot.sent)

    async def fake_engines():
        return [{"id": "splash", "name": "Splash", "available": True}, {"id": "codex", "name": "Codex", "available": True}]
    monkeypatch.setattr(dc.tg, "engines", fake_engines)
    asyncio.run(dc.handle(dm(5555555, "!engine 2")))
    assert dc.settings()["allowed"][0]["engine"] == "codex"
    asyncio.run(dc.handle(dm(5555555, "!nope")))
    assert "Unknown command" in bot.texts()[-1]


class FakeWS:
    """Plays Discord's side of one gateway connection."""
    def __init__(self, events, close_code=1000):
        self.incoming = [json.dumps(e) for e in events]
        self.out = []
        self.close_code = close_code

    async def __aenter__(self):
        return self

    async def __aexit__(self, *a):
        return False

    async def recv(self):
        return self.incoming.pop(0)

    def __aiter__(self):
        return self

    async def __anext__(self):
        await asyncio.sleep(0)
        if not self.incoming:
            raise StopAsyncIteration
        return self.incoming.pop(0)

    async def send(self, data):
        self.out.append(json.loads(data))

    async def close(self, code=1000):
        self.close_code = code


def test_gateway_session(bot, monkeypatch):
    handled = []

    async def fake_handle(msg):
        handled.append(msg["content"])
    monkeypatch.setattr(dc, "handle", fake_handle)
    ws = FakeWS([{"op": 10, "d": {"heartbeat_interval": 45000}},
                 {"op": 0, "s": 1, "t": "READY", "d": {"session_id": "sess", "resume_gateway_url": "wss://resume.example"}},
                 {"op": 0, "s": 2, "t": "MESSAGE_CREATE", "d": dm(5555555, "hello")},
                 {"op": 7, "d": None}])
    urls = []
    monkeypatch.setattr(dc, "connect", lambda url: urls.append(url) or ws)

    async def run():
        out = await dc.session(TOKEN)
        await asyncio.sleep(0.01)
        return out
    out = asyncio.run(run())
    assert urls == ["wss://gateway.example/?v=10&encoding=json"]
    ident = ws.out[0]
    assert ident["op"] == 2 and ident["d"]["intents"] == 1 << 12 and ident["d"]["token"] == TOKEN
    assert handled == ["hello"]
    assert out == {"seq": 2, "session_id": "sess", "url": "wss://resume.example"}
    # the next connection resumes
    ws2 = FakeWS([{"op": 10, "d": {"heartbeat_interval": 45000}}])
    monkeypatch.setattr(dc, "connect", lambda url: urls.append(url) or ws2)
    asyncio.run(dc.session(TOKEN, out))
    assert urls[-1] == "wss://resume.example/?v=10&encoding=json"
    assert ws2.out[0] == {"op": 6, "d": {"token": TOKEN, "session_id": "sess", "seq": 2}}
    # a refused token stops the bot
    ws3 = FakeWS([{"op": 10, "d": {"heartbeat_interval": 45000}}], close_code=4004)
    monkeypatch.setattr(dc, "connect", lambda url: ws3)
    with pytest.raises(dc.Fatal):
        asyncio.run(dc.session(TOKEN))


def test_api_and_notifications(bot):
    app = FastAPI()
    app.include_router(dc.router)
    with TestClient(app, base_url="http://127.0.0.1:8090", client=("127.0.0.1", 5000)) as c:
        assert c.put("/api/v1/discord/token", headers=HEADERS, json={"token": "x" * 60}).status_code == 422
        r = c.put("/api/v1/discord/token", headers=HEADERS, json={"token": "Bot " + TOKEN})
        assert r.status_code == 200, r.text
        v = r.json()
        assert v["bot"]["username"] == "mac_bot" and v["enabled"] and TOKEN not in r.text
        assert "client_id=4242424242" in v["links"]["add_to_server"]
        p = c.post("/api/v1/discord/pair", headers=HEADERS).json()["pairing"]
        assert p["message"] == "pair " + p["code"] and len(p["code"]) == 8
        dc.change(requests=[{"id": "9999999", "name": "Ola"}])
        r = c.post("/api/v1/discord/allow", headers=HEADERS, json={"id": "9999999"})
        assert [u["id"] for u in r.json()["allowed"]] == ["9999999"] and not r.json()["requests"]
        assert dc.settings()["allowed"][0]["channel"] == "dm-9999999"
        assert c.post("/api/v1/discord/allow", headers=HEADERS, json={"id": "abc"}).status_code == 422
        assert c.post("/api/v1/discord/test", headers=HEADERS).json()["sent"] == 1
        dc.send_notification("Disk almost full", "5 GB left", "warning")
        assert bot.texts()[-1].startswith("⚠️ **Disk almost full**")
        c.put("/api/v1/discord/settings", headers=HEADERS, json={"notify": False})
        assert dc.notify_targets() == []
        assert c.delete("/api/v1/discord/allowed/9999999", headers=HEADERS).json()["allowed"] == []


def test_answer_goes_through_the_gateway(bot, client, fake):  # noqa: F811
    dc.change(allowed=[{"id": "5555555", "name": "Marek"}])
    user = dc.settings()["allowed"][0]
    reply = asyncio.run(dc.answer(user, "Say hello", "splash", "default"))
    assert reply.strip()
    conv = dc.settings()["allowed"][0]["conversation"]
    assert client.get(f"/api/v1/ai/conversations/{conv}", headers=HEADERS).json()["title"].startswith("Discord:")
