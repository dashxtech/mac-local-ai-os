"""iMessage: chat.db reading, allowlist, pairing, chat, API and notifications."""
import asyncio
import sqlite3
import time

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from tests.test_gateway_persistence import HEADERS, client, fake  # noqa: F401
from app.services import chat_channel, imessage as im

APPLE_NOW = int((time.time() - im.APPLE_EPOCH) * 1e9)


def make_db(path):
    db = sqlite3.connect(path)
    db.executescript("""
    CREATE TABLE handle (ROWID INTEGER PRIMARY KEY, id TEXT);
    CREATE TABLE message (ROWID INTEGER PRIMARY KEY, text TEXT, attributedBody BLOB, date INTEGER,
                          handle_id INTEGER, is_from_me INTEGER, cache_has_attachments INTEGER DEFAULT 0);
    CREATE TABLE chat (ROWID INTEGER PRIMARY KEY, style INTEGER);
    CREATE TABLE chat_message_join (chat_id INTEGER, message_id INTEGER);
    CREATE TABLE attachment (ROWID INTEGER PRIMARY KEY, filename TEXT, mime_type TEXT, total_bytes INTEGER);
    CREATE TABLE message_attachment_join (message_id INTEGER, attachment_id INTEGER);
    INSERT INTO handle VALUES (1, '+48600100200'), (2, 'stranger@example.com');
    INSERT INTO chat VALUES (1, 45), (2, 43);
    """)
    db.commit()
    return db


def add(db, rowid, handle, text=None, body=None, me=0, chat=1, date=None):
    db.execute("INSERT INTO message (ROWID, text, attributedBody, date, handle_id, is_from_me) VALUES (?,?,?,?,?,?)",
               (rowid, text, body, APPLE_NOW if date is None else date, handle, me))
    db.execute("INSERT INTO chat_message_join VALUES (?, ?)", (chat, rowid))
    db.commit()


@pytest.fixture
def mac(tmp_path, monkeypatch):
    monkeypatch.setattr(im, "SETTINGS_FILE", tmp_path / "imessage.json")
    monkeypatch.setattr(im, "DB_PATH", tmp_path / "chat.db")
    monkeypatch.setattr(im, "SUPPORTED", True)
    sent = []
    monkeypatch.setattr(im, "RUN", lambda args: (sent.append((args[3], args[4])), (0, ""))[1])
    db = make_db(tmp_path / "chat.db")
    m = type("Mac", (), {})()
    m.db, m.sent = db, sent
    return m


def test_decode_attributed_body():
    blob = b"\x04\x0bstreamtyped\x81\xe8\x03\x84\x01@\x84\x84\x84\x12NSAttributedString\x00\x84\x84\x08NSObject" \
           b"\x00\x85\x92\x84\x84\x84\x08NSString\x01\x94\x84\x01+\x05Hello\x86\x84"
    assert im.decode_body(blob) == "Hello"
    long_text = "z" * 300
    blob2 = b"\x84\x08NSString\x01\x94\x84\x01+\x81" + (300).to_bytes(2, "little") + long_text.encode() + b"\x86"
    assert im.decode_body(blob2) == long_text
    assert im.decode_body(None) == "" and im.decode_body(b"nothing") == ""


def test_normalize():
    assert im.normalize("+48 600-100-200") == "+48600100200"
    assert im.normalize("Marek@Example.com") == "marek@example.com"
    assert im.normalize("hello") is None


def test_flow(mac, monkeypatch):
    add(mac.db, 1, 1, "old message")
    im.change(enabled=True, pairing={"code": "12345678", "expires": time.time() + 60})
    assert asyncio.run(im.poll_once()) == 0 and im.settings()["last_rowid"] == 1     # history skipped

    add(mac.db, 2, 2, "hello?")                                   # stranger: listed, never answered
    add(mac.db, 3, 1, "group hi", chat=2)                         # group chat: ignored
    add(mac.db, 4, 1, "mine", me=1)                               # own message: not read
    add(mac.db, 5, 1, "pair 12345678")
    asyncio.run(im.poll_once())
    s = im.settings()
    assert [r["id"] for r in s["requests"]] == ["stranger@example.com"]
    assert [u["id"] for u in s["allowed"]] == ["+48600100200"] and s["pairing"] is None
    assert [to for to, _ in mac.sent] == ["+48600100200"] and "Connected" in mac.sent[0][1]

    seen = {}

    async def fake_answer(user, text, engine, masking, **kw):
        seen.update(text=text, engine=engine, channel=kw["channel"])
        kw["remember"]("conv1")
        return "Jutro słońce."
    monkeypatch.setattr(chat_channel.tg, "answer", fake_answer)
    body = b"\x84\x08NSString\x01\x94\x84\x01+\x0bJaka pogoda\x86"
    add(mac.db, 6, 1, None, body=body)                            # text only in attributedBody
    add(mac.db, 7, 1, "too late", date=APPLE_NOW - int(3600 * 1e9))
    asyncio.run(im.poll_once())
    assert seen == {"text": "Jaka pogoda", "engine": "auto", "channel": "iMessage"}
    assert mac.sent[-1] == ("+48600100200", "Jutro słońce.")
    assert im.settings()["allowed"][0]["conversation"] == "conv1" and im.settings()["last_rowid"] == 7
    assert len(mac.sent) == 2

    add(mac.db, 8, 1, "/new")
    asyncio.run(im.poll_once())
    assert im.settings()["allowed"][0]["conversation"] is None and "New conversation" in mac.sent[-1][1]


def test_no_access_message(mac, monkeypatch, tmp_path):
    monkeypatch.setattr(im, "DB_PATH", tmp_path / "missing" / "chat.db")
    with pytest.raises(sqlite3.Error) as e:
        im.latest_rowid()
    assert "Full Disk Access" in im.access_problem(e.value)


def test_send_errors(mac, monkeypatch):
    monkeypatch.setattr(im, "RUN", lambda args: (1, "execution error: Not authorized to send Apple events (-1743)"))
    with pytest.raises(RuntimeError, match="Automation"):
        im.send_sync("+48600100200", "hi")


def test_api_and_notifications(mac):
    app = FastAPI()
    app.include_router(im.router)
    with TestClient(app, base_url="http://127.0.0.1:8090", client=("127.0.0.1", 5000)) as c:
        r = c.post("/api/v1/imessage/pair", headers=HEADERS)
        assert r.json()["enabled"] and len(r.json()["pairing"]["code"]) == 8
        assert c.post("/api/v1/imessage/allow", headers=HEADERS, json={"id": "600100200"}).status_code == 422
        r = c.post("/api/v1/imessage/allow", headers=HEADERS, json={"id": "+48 600 100 200", "name": "Marek"})
        assert r.json()["allowed"][0]["id"] == "+48600100200"
        assert c.post("/api/v1/imessage/test", headers=HEADERS).json()["sent"] == 1
        im.send_notification("Disk almost full", "5 GB left", "warning")
        assert mac.sent[-1] == ("+48600100200", "Warning: Disk almost full\n5 GB left")
        c.put("/api/v1/imessage/settings", headers=HEADERS, json={"notify": False})
        assert im.notify_targets() == []
        assert c.delete("/api/v1/imessage/allowed/+48600100200", headers=HEADERS).json()["allowed"] == []
