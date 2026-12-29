"""WhatsApp Cloud API: signed webhook, allowlist, pairing, chat, 24 h window, API."""
import asyncio
import hashlib
import hmac
import json
import time

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from tests.test_gateway_persistence import HEADERS  # noqa: F401
from tests.test_users_lan import env, local  # noqa: F401
from app.services import chat_channel, whatsapp as wa

TOKEN = "EAAG" + "a" * 60
SECRET = "0123456789abcdef0123456789abcdef"


@pytest.fixture
def biz(tmp_path, monkeypatch):
    monkeypatch.setattr(wa, "SETTINGS_FILE", tmp_path / "whatsapp.json")
    monkeypatch.setattr(wa, "TOKEN", TOKEN)
    monkeypatch.setattr(wa, "SECRET_VALUE", SECRET)
    wa._seen.clear()
    wa._refused_at.clear()
    sent = []

    def handler(request):
        path = request.url.path
        body = json.loads(request.content or b"{}")
        sent.append((request.method, path, body, request.headers.get("authorization")))
        if path.endswith("/1234567890") and request.method == "GET":
            return httpx.Response(200, json={"display_phone_number": "+1 555 0100", "verified_name": "Mac AI"})
        if path.endswith("/777") and request.method == "GET":
            return httpx.Response(200, json={"url": "https://lookaside.fbsbx.com/x", "file_size": 10})
        if request.url.host == "lookaside.fbsbx.com":
            return httpx.Response(200, content=b"\x89PNG\r\n\x1a\n" + b"0" * 20)
        return httpx.Response(200, json={"messages": [{"id": "wamid.1"}]})
    monkeypatch.setattr(wa, "transport", httpx.MockTransport(handler))
    b = type("Biz", (), {})()
    b.sent = sent
    b.texts = lambda: [(body["to"], body["text"]["body"]) for m, p, body, _ in sent if p.endswith("/messages")]
    return b


def incoming(uid, text=None, mid=None, kind="text", **extra):
    msg = {"from": uid, "id": mid or f"wamid.{time.time_ns()}", "timestamp": str(int(time.time())), "type": kind}
    if kind == "text":
        msg["text"] = {"body": text}
    msg.update(extra)
    return {"object": "whatsapp_business_account", "entry": [{"id": "1", "changes": [{"field": "messages", "value": {
        "messaging_product": "whatsapp", "metadata": {"phone_number_id": "1234567890"},
        "contacts": [{"wa_id": uid, "profile": {"name": "Marek"}}], "messages": [msg]}}]}]}


def sign(body):
    return "sha256=" + hmac.new(SECRET.encode(), body, hashlib.sha256).hexdigest()


def run(payload):
    for m, name in wa.messages_in(payload):
        asyncio.run(wa.handle(m, name))


def test_flow(biz, monkeypatch):
    wa.change(enabled=True, phone_number_id="1234567890", number={"display": "+1 555 0100"},
              pairing={"code": "12345678", "expires": time.time() + 60})
    run(incoming("48111222333", "hi"))
    assert "private" in biz.texts()[-1][1] and wa.settings()["requests"][0]["name"] == "Marek"
    run(incoming("48111222333", "again"))
    assert len(biz.texts()) == 1                                  # refusal at most once per 10 min
    other = incoming("48600100200", "pair 12345678")
    other["entry"][0]["changes"][0]["value"]["metadata"]["phone_number_id"] = "999"
    run(other)                                                    # another business number: ignored
    assert not wa.settings()["allowed"]
    run(incoming("48600100200", "pair 12345678", mid="wamid.p"))
    run(incoming("48600100200", "pair 12345678", mid="wamid.p"))  # Meta retry: handled once
    s = wa.settings()
    assert [u["id"] for u in s["allowed"]] == ["48600100200"] and s["pairing"] is None
    assert sum("Connected" in t for _, t in biz.texts()) == 1

    seen = {}

    async def fake_answer(user, text, engine, masking, **kw):
        seen.update(text=text, channel=kw["channel"])
        return "Jutro słońce."
    monkeypatch.setattr(chat_channel.tg, "answer", fake_answer)
    run(incoming("48600100200", "Jaka pogoda?"))
    assert seen == {"text": "Jaka pogoda?", "channel": "WhatsApp"} and biz.texts()[-1] == ("48600100200", "Jutro słońce.")
    run(incoming("48600100200", kind="image", image={"id": "777", "caption": "co to?"}))
    assert seen["text"].startswith("co to?") and "<image" in seen["text"]
    run(incoming("48600100200", kind="audio", audio={"id": "1"}))
    assert "Only text and pictures" in biz.texts()[-1][1]
    old = incoming("48600100200", "stare")
    old["entry"][0]["changes"][0]["value"]["messages"][0]["timestamp"] = str(int(time.time()) - 3600)
    n = len(biz.texts())
    run(old)
    assert len(biz.texts()) == n
    assert all(a == f"Bearer {TOKEN}" for *_, a in biz.sent if a)


def test_webhook_signature_and_verify(biz, monkeypatch):
    wa.change(enabled=True, phone_number_id="1234567890", number={"display": "+1 555 0100"}, verify_token="vt-1")
    handled = []

    async def fake_safe(m, name):
        handled.append(m["text"]["body"])
    monkeypatch.setattr(wa, "_safe", fake_safe)
    app = FastAPI()
    app.include_router(wa.public)
    with TestClient(app) as c:
        q = {"hub.mode": "subscribe", "hub.verify_token": "vt-1", "hub.challenge": "42"}
        assert c.get("/api/v1/whatsapp/webhook", params=q).text == "42"
        assert c.get("/api/v1/whatsapp/webhook", params={**q, "hub.verify_token": "no"}).status_code == 403
        body = json.dumps(incoming("48600100200", "hej")).encode()
        assert c.post("/api/v1/whatsapp/webhook", content=body).status_code == 401
        assert c.post("/api/v1/whatsapp/webhook", content=body,
                      headers={"x-hub-signature-256": "sha256=" + "0" * 64}).status_code == 401
        r = c.post("/api/v1/whatsapp/webhook", content=body, headers={"x-hub-signature-256": sign(body)})
        assert r.status_code == 200 and handled == ["hej"]
    assert wa.STATE["refused_signatures"] >= 2
    monkeypatch.setattr(wa, "SECRET_VALUE", "")
    assert not wa.signature_ok(body, sign(body))                  # no app secret saved: nothing accepted


def test_api_window_and_notifications(biz):
    app = FastAPI()
    app.include_router(wa.router)
    with TestClient(app, base_url="http://127.0.0.1:8090", client=("127.0.0.1", 5000)) as c:
        assert c.put("/api/v1/whatsapp/connect", headers=HEADERS,
                     json={"phone_number_id": "1234567890", "token": TOKEN, "app_secret": "nope"}).status_code == 422
        r = c.put("/api/v1/whatsapp/connect", headers=HEADERS,
                  json={"phone_number_id": "1234567890", "token": TOKEN, "app_secret": SECRET})
        v = r.json()
        assert r.status_code == 200 and v["number"]["name"] == "Mac AI" and v["verify_token"] and TOKEN not in r.text
        r = c.post("/api/v1/whatsapp/allow", headers=HEADERS, json={"id": "+48 600 100 200"})
        assert r.json()["allowed"][0]["id"] == "48600100200" and not r.json()["allowed"][0]["in_window"]
        assert c.post("/api/v1/whatsapp/test", headers=HEADERS).status_code == 409
        assert wa.notify_targets() == []                          # outside the 24 h window
        wa.update_user("48600100200", last_seen=time.time())
        assert c.post("/api/v1/whatsapp/test", headers=HEADERS).json()["sent"] == 1
        wa.send_notification("Disk almost full", "5 GB left", "warning")
        assert biz.texts()[-1] == ("48600100200", "Warning: *Disk almost full*\n5 GB left")
        r = c.delete("/api/v1/whatsapp/connect", headers=HEADERS)
        assert not r.json()["enabled"] and r.json()["number"] is None


def test_webhook_passes_lan_guard_without_login(env, monkeypatch, tmp_path):  # noqa: F811
    """Meta reaches the webhook through DashX without a login; the app's API still needs one."""
    from app.services import remote_access
    env.include_router(remote_access.router)
    env.include_router(wa.public)
    env.include_router(wa.router)
    monkeypatch.setattr(wa, "SETTINGS_FILE", tmp_path / "whatsapp.json")
    wa.change(verify_token="vt-2")
    host = "acme-app-laios.access.eu.dashxtech.com"
    c = TestClient(env, base_url=f"https://{host}", client=("127.0.0.1", 50001))
    hdr = {"host": host, "x-forwarded-for": "93.184.216.34", "x-forwarded-proto": "https"}
    local(env).put("/api/v1/security/remote-access", headers=HEADERS, json={"mode": "dashx"})
    q = {"hub.mode": "subscribe", "hub.verify_token": "vt-2", "hub.challenge": "7"}
    assert c.get("/api/v1/whatsapp/webhook", params=q, headers=hdr).text == "7"
    assert c.get("/api/v1/whatsapp", headers=hdr).status_code == 401
