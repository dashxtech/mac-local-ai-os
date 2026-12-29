"""Telegram bot: allowlist, pairing, chat, commands, API."""
import asyncio
import json
import time

import httpx
import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient

from tests.test_gateway_persistence import HEADERS, client, fake  # noqa: F401
from app.services import telegram as tg

TOKEN = "123456789:AAAbbbCCCdddEEEfffGGGhhhIIIjjjKKKl"


@pytest.fixture
def bot(tmp_path, monkeypatch):
    monkeypatch.setattr(tg, "SETTINGS_FILE", tmp_path / "telegram.json")
    monkeypatch.setattr(tg, "TOKEN", TOKEN)
    sent = []

    def handler(request):
        method = request.url.path.rsplit("/", 1)[-1]
        body = json.loads(request.content or b"{}")
        sent.append((method, body))
        if method == "getMe":
            return httpx.Response(200, json={"ok": True, "result": {"id": 42, "username": "my_mac_bot", "first_name": "Mac"}})
        return httpx.Response(200, json={"ok": True, "result": True})
    monkeypatch.setattr(tg, "transport", httpx.MockTransport(handler))
    tg._refused_at.clear()
    tg._user_locks.clear()
    bot = type("Bot", (), {})()
    bot.sent = sent
    bot.texts = lambda: [b.get("text", "") for m, b in sent if m == "sendMessage"]
    return bot


def msg(uid, text, **extra):
    return {"update_id": 1, "message": {"message_id": 1, "chat": {"id": uid, "type": "private"},
                                        "from": {"id": uid, "first_name": "Marek", "username": "marek"},
                                        "text": text, **extra}}


def test_stranger_is_refused_and_listed(bot):
    asyncio.run(tg.handle(msg(777, "hej")))
    assert "private" in bot.texts()[-1] and "777" in bot.texts()[-1]
    assert tg.settings()["requests"][0]["id"] == 777
    asyncio.run(tg.handle(msg(777, "again")))          # no second refusal within 10 min
    assert len(bot.texts()) == 1 and len(tg.settings()["requests"]) == 1


def test_pairing_and_chat(bot, monkeypatch):
    tg.change(bot={"id": 42, "username": "my_mac_bot"}, enabled=True,
              pairing={"code": "abc123", "expires": time.time() + 60})
    asyncio.run(tg.handle(msg(5, "/start wrong")))
    assert not tg.settings()["allowed"]
    asyncio.run(tg.handle(msg(5, "/start abc123")))
    s = tg.settings()
    assert s["allowed"][0]["id"] == 5 and s["pairing"] is None
    seen = {}

    async def fake_answer(user, text, engine, masking):
        seen.update(text=text, engine=engine, masking=masking)
        await asyncio.sleep(0.05)
        return "**Jutro** słońce, `20°C`."
    monkeypatch.setattr(tg, "answer", fake_answer)
    asyncio.run(tg.handle(msg(5, "Jaka jutro pogoda?")))
    assert seen == {"text": "Jaka jutro pogoda?", "engine": "auto", "masking": "default"}
    last = [b for m, b in bot.sent if m == "sendMessage"][-1]
    assert last["parse_mode"] == "HTML" and last["text"] == "<b>Jutro</b> słońce, <code>20°C</code>."
    assert any(m == "sendChatAction" for m, _ in bot.sent)
    # an expired code does nothing
    tg.change(pairing={"code": "old", "expires": time.time() - 1})
    asyncio.run(tg.handle(msg(6, "/start old")))
    assert [u["id"] for u in tg.settings()["allowed"]] == [5]


def test_commands(bot, monkeypatch):
    tg.change(allowed=[{"id": 5, "name": "Marek", "conversation": "c1"}])

    async def fake_engines():
        return [{"id": "splash", "name": "Splash", "available": True}, {"id": "codex", "name": "Codex", "available": True},
                {"id": "antigravity", "name": "Antigravity", "available": False}]
    monkeypatch.setattr(tg, "engines", fake_engines)
    asyncio.run(tg.handle(msg(5, "/engine")))
    assert "1. Splash" in bot.texts()[-1] and "Antigravity" not in bot.texts()[-1]
    asyncio.run(tg.handle(msg(5, "/engine 2")))
    u = tg.settings()["allowed"][0]
    assert u["engine"] == "codex" and u["conversation"] is None
    asyncio.run(tg.handle(msg(5, "/new")))
    asyncio.run(tg.handle(msg(5, "/nope")))
    assert "Unknown command" in bot.texts()[-1]
    asyncio.run(tg.handle(msg(5, "", audio={"file_id": "x"})))
    assert "not to audio files" in bot.texts()[-1]
    # groups are ignored
    n = len(bot.sent)
    upd = msg(5, "hi")
    upd["message"]["chat"]["type"] = "group"
    asyncio.run(tg.handle(upd))
    assert len(bot.sent) == n


def test_voice_message_is_answered_like_text(bot, monkeypatch):
    from app.services import voice
    tg.change(allowed=[{"id": 5, "name": "Marek"}])
    state = {"ready": False, "text": " Jaka jutro pogoda?"}
    asked = []

    async def fake_download(file_id):
        return b"OggS" + file_id.encode()

    async def fake_transcribe(data, language=None):
        assert data == b"OggSv1"
        if state["text"] is None:
            raise HTTPException(422, "damaged voice message")
        return {"text": state["text"].strip()}

    async def fake_answer(user, text, engine, masking):
        asked.append(text)
        return "Słońce."
    monkeypatch.setattr(voice, "status", lambda: {"ready": state["ready"]})
    monkeypatch.setattr(voice, "transcribe", fake_transcribe)
    monkeypatch.setattr(tg, "download", fake_download)
    monkeypatch.setattr(tg, "answer", fake_answer)

    def say(**extra):
        asyncio.run(tg.handle(msg(5, "", voice={"file_id": "v1", "duration": 3, **extra})))
    say()
    assert "Add-ons" in bot.texts()[-1] and not asked       # Whisper is not installed
    state["ready"] = True
    say()
    assert asked == ["Jaka jutro pogoda?"]
    assert bot.texts()[-2:] == ["🎙 “Jaka jutro pogoda?”", "Słońce."]
    say(duration=3600)
    assert "too long" in bot.texts()[-1]
    state["text"] = ""
    say()
    assert "no words" in bot.texts()[-1]
    state["text"] = None
    say()
    assert "damaged voice message" in bot.texts()[-1] and len(asked) == 1
    asyncio.run(tg.handle(msg(6, "", voice={"file_id": "v1", "duration": 3})))
    assert "private" in bot.texts()[-1]                     # strangers are not listened to


def test_formatting():
    assert tg.to_html("# Title\n- a <b>\n```py\nx<1\n```") == "<b>Title</b>\n• a &lt;b&gt;\n<pre>x&lt;1</pre>"
    long = ("word " * 300 + "\n\n") * 6
    parts = tg.chunks(long, 2000)
    assert all(len(p) <= 2000 for p in parts) and len(parts) >= 3


def test_api(bot):
    app = FastAPI()
    app.include_router(tg.router)
    with TestClient(app, base_url="http://127.0.0.1:8090", client=("127.0.0.1", 5000)) as c:
        assert c.put("/api/v1/telegram/token", headers=HEADERS, json={"token": "not a token at all, nope"}).status_code == 422
        r = c.put("/api/v1/telegram/token", headers=HEADERS, json={"token": TOKEN})
        assert r.status_code == 200, r.text
        assert r.json()["bot"]["username"] == "my_mac_bot" and r.json()["enabled"]
        assert TOKEN not in r.text
        p = c.post("/api/v1/telegram/pair", headers=HEADERS).json()["pairing"]
        assert p["link"].startswith("https://t.me/my_mac_bot?start=")
        tg.change(requests=[{"id": 9, "name": "Ola"}])
        r = c.post("/api/v1/telegram/allow", headers=HEADERS, json={"id": 9})
        assert [u["id"] for u in r.json()["allowed"]] == [9] and not r.json()["requests"]
        assert c.put("/api/v1/telegram/settings", headers=HEADERS, json={"engine": "rm -rf"}).status_code == 422
        assert c.put("/api/v1/telegram/settings", headers=HEADERS, json={"engine": "splash", "notify": False}).json()["engine"] == "splash"
        assert c.post("/api/v1/telegram/test", headers=HEADERS).json()["sent"] == 1
        assert tg.notify_targets() == []           # notify switched off
        r = c.delete("/api/v1/telegram/allowed/9", headers=HEADERS)
        assert r.json()["allowed"] == []


def test_answer_goes_through_the_gateway(bot, client, fake):  # noqa: F811
    tg.change(allowed=[{"id": 5, "name": "Marek"}])
    user = tg.settings()["allowed"][0]
    reply = asyncio.run(tg.answer(user, "Say hello", "splash", "default"))
    assert reply.strip()
    conv = tg.settings()["allowed"][0]["conversation"]
    msgs = client.get(f"/api/v1/ai/conversations/{conv}", headers=HEADERS).json()["messages"]
    assert msgs[0]["content"] == "Say hello" and msgs[-1]["content"] == reply
    assert client.get(f"/api/v1/ai/conversations/{conv}", headers=HEADERS).json()["title"].startswith("Telegram:")
    # the conversation was deleted in Ask AI: a new one starts
    client.delete(f"/api/v1/ai/conversations/{conv}", headers=HEADERS)
    user = tg.settings()["allowed"][0]
    assert asyncio.run(tg.answer(user, "Again", "splash", "default")).strip()
    assert tg.settings()["allowed"][0]["conversation"] != conv


def test_star_in_a_file_name_does_not_break_formatting():
    from app.services.telegram import to_html
    assert to_html("**3. Files:**\n`config.*`, `.env`, `settings.*` and *this*") == (
        "<b>3. Files:</b>\n<code>config.*</code>, <code>.env</code>, <code>settings.*</code> and <i>this</i>")
    assert to_html("config.*, .env, settings.* here") == "config.*, .env, settings.* here"
    assert to_html("**run `ls *.py`** and *`a*b`*") == (
        "<b>run <code>ls *.py</code></b> and <i><code>a*b</code></i>")
    assert to_html("* one\n* two") == "• one\n• two"
