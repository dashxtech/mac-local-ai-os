"""WhatsApp: talk to Mac Local AI OS through Meta's official WhatsApp Cloud API.

No WhatsApp Web scraping and no unofficial clients (that breaks WhatsApp's
terms and gets numbers banned). You create a free WhatsApp app at
developers.facebook.com, which gives a business phone number (a test number
is fine), and paste here:
* the phone number ID,
* a permanent access token (System User token) - kept in the Keychain as "whatsapp-token",
* the app secret - kept as "whatsapp-app-secret"; every incoming webhook
  must be signed with it (X-Hub-Signature-256) or it is refused.

Meta delivers messages to a webhook, so this needs Remote access with a
public address (DashX): https://<your address>/api/v1/whatsapp/webhook.

Only numbers on the allowlist get answers ("pair <code>" or added in the app).
WhatsApp lets a business answer freely only within 24 hours of the person's
last message, so notifications go only to people who wrote in the last 24 h.
"""
import asyncio
import hashlib
import hmac
import json
import logging
import os
import re
import secrets
import time
from collections import deque

import httpx
from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import PlainTextResponse
from pydantic import BaseModel, ConfigDict, Field

from app.core.config import DATA_DIR
from app.services import audit_log, chat_channel
from app.services import telegram as tg

log = logging.getLogger(__name__)
GRAPH = "https://graph.facebook.com/" + os.environ.get("LOCAL_AI_GRAPH_VERSION", "v24.0")
SETTINGS_FILE = DATA_DIR / "whatsapp.json"
SECRET = "whatsapp-token"
APP_SECRET = "whatsapp-app-secret"
WEBHOOK_PATH = "/api/v1/whatsapp/webhook"
PAIR_MINUTES = 10
WINDOW = 24 * 3600
MAX_PICTURE = 20 * 1024 * 1024
MAX_BODY = 1024 * 1024
WA_ID = re.compile(r"^\d{6,16}$")
transport = None               # tests: httpx.MockTransport
TOKEN = None                   # tests: fake token / app secret instead of the Keychain
SECRET_VALUE = None
STATE = {"last_ok": None, "last_error": None, "handled": 0, "refused_signatures": 0}
_seen = deque(maxlen=300)
_refused_at = {}
_tasks = set()


class WhatsAppError(Exception):
    pass


# ---- settings ------------------------------------------------------------------------

def settings():
    try:
        raw = json.loads(SETTINGS_FILE.read_text())
        raw = raw if isinstance(raw, dict) else {}
    except (OSError, ValueError):
        raw = {}
    return {
        "enabled": raw.get("enabled") is True,
        "phone_number_id": str(raw.get("phone_number_id") or "")[:30],
        "number": raw.get("number") if isinstance(raw.get("number"), dict) else None,
        "verify_token": str(raw.get("verify_token") or ""),
        "engine": str(raw.get("engine") or "auto")[:60],
        "masking": raw.get("masking") if raw.get("masking") in ("default", "off", "full") else "default",
        "notify": raw.get("notify", True) is not False,
        "allowed": [u for u in raw.get("allowed") or [] if isinstance(u, dict) and WA_ID.match(str(u.get("id") or ""))],
        "requests": [r for r in raw.get("requests") or [] if isinstance(r, dict)][-20:],
        "pairing": raw.get("pairing") if isinstance(raw.get("pairing"), dict) else None,
    }


def save_settings(s):
    SETTINGS_FILE.parent.mkdir(parents=True, exist_ok=True)
    tmp = SETTINGS_FILE.with_suffix(".tmp")
    tmp.write_text(json.dumps(s, indent=1))
    os.chmod(tmp, 0o600)
    os.replace(tmp, SETTINGS_FILE)


def change(**fields):
    s = settings()
    s.update(fields)
    save_settings(s)
    return s


def token():
    if TOKEN is not None:
        return TOKEN
    from app.services import vault
    return vault.get_secret(SECRET)


def app_secret():
    if SECRET_VALUE is not None:
        return SECRET_VALUE
    from app.services import vault
    return vault.get_secret(APP_SECRET)


def allowed_user(s, uid):
    return next((u for u in s["allowed"] if u["id"] == uid), None)


def update_user(uid, **fields):
    s = settings()
    for u in s["allowed"]:
        if u["id"] == uid:
            u.update(fields)
    save_settings(s)


def digits(number):
    d = re.sub(r"[^\d]", "", number or "")
    return d if WA_ID.match(d) else None


def webhook_url():
    from app.services import remote_access
    url = (remote_access.settings().get("app_url") or "").rstrip("/")
    return url + WEBHOOK_PATH if url.startswith("https://") else None


# ---- Graph API ----------------------------------------------------------------------------

def _client(timeout=30):
    return httpx.AsyncClient(transport=transport, timeout=httpx.Timeout(timeout, connect=10))


async def call(method, path, tok=None, body=None):
    tok = tok or token()
    if not tok:
        raise WhatsAppError("No access token saved")
    try:
        async with _client() as c:
            r = await c.request(method, GRAPH + path, headers={"Authorization": f"Bearer {tok}"}, json=body)
    except httpx.HTTPError as exc:
        raise WhatsAppError(f"WhatsApp is not reachable ({type(exc).__name__})")
    try:
        data = r.json()
    except ValueError:
        data = {}
    if r.status_code >= 400:
        err = (data.get("error") or {}) if isinstance(data, dict) else {}
        raise WhatsAppError(str(err.get("message") or f"WhatsApp answered HTTP {r.status_code}")[:300])
    return data


async def send_text(to, text):
    s = settings()
    if not s["phone_number_id"]:
        raise WhatsAppError("WhatsApp is not connected")
    await call("POST", f"/{s['phone_number_id']}/messages",
               body={"messaging_product": "whatsapp", "recipient_type": "individual", "to": to,
                     "type": "text", "text": {"body": text, "preview_url": False}})


async def download(media_id):
    if not re.fullmatch(r"\d{1,30}", str(media_id or "")):
        raise WhatsAppError("Unexpected media id")
    info = await call("GET", f"/{media_id}")
    if int(info.get("file_size") or 0) > MAX_PICTURE:
        raise WhatsAppError("The picture is too large (max 20 MB)")
    url = str(info.get("url") or "")
    if not url.startswith("https://"):
        raise WhatsAppError("Unexpected media address")
    async with _client(60) as c:
        r = await c.get(url, headers={"Authorization": f"Bearer {token()}"})
    if r.status_code != 200 or len(r.content) > MAX_PICTURE:
        raise WhatsAppError("Could not download the picture from WhatsApp")
    return r.content


class WhatsApp(chat_channel.Channel):
    name = "WhatsApp"
    source = "whatsapp"
    max_len = 4000          # WhatsApp allows 4096 characters per text message

    async def send_raw(self, to, text):
        await send_text(to, text)

    def update_user(self, uid, **fields):
        update_user(uid, **fields)


CHANNEL = WhatsApp()


# ---- incoming ----------------------------------------------------------------------------------

def signature_ok(body, header):
    secret = app_secret()
    if not secret or not header or not header.startswith("sha256="):
        return False
    good = hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()
    return hmac.compare_digest(good, header[7:].strip().lower())


def messages_in(payload):
    """(message, contact name) pairs from a webhook payload for our number."""
    s = settings()
    out = []
    for entry in (payload.get("entry") or []) if isinstance(payload, dict) else []:
        for ch in entry.get("changes") or []:
            value = ch.get("value") or {}
            meta = value.get("metadata") or {}
            if s["phone_number_id"] and str(meta.get("phone_number_id")) != s["phone_number_id"]:
                continue
            names = {c.get("wa_id"): (c.get("profile") or {}).get("name") for c in value.get("contacts") or []}
            for m in value.get("messages") or []:
                if isinstance(m, dict):
                    out.append((m, names.get(m.get("from"))))
    return out


async def handle(msg, name=None):
    uid = str(msg.get("from") or "")
    mid = msg.get("id")
    if not WA_ID.match(uid) or (mid and mid in _seen):
        return
    if mid:
        _seen.append(mid)
    if time.time() - int(msg.get("timestamp") or time.time()) > 600:
        return                                         # Meta retried an old one; do not answer late
    s = settings()
    kind = msg.get("type")
    text = ((msg.get("text") or {}).get("body") or "") if kind == "text" else \
        ((msg.get("image") or {}).get("caption") or "") if kind == "image" else ""
    text = text.strip()
    who = str(name or uid)[:60]

    if text.lower().startswith("pair "):
        code = text.split(maxsplit=1)[1].strip()
        p = s["pairing"]
        if p and secrets.compare_digest(code, str(p.get("code"))) and time.time() < p.get("expires", 0):
            if not allowed_user(s, uid):
                s["allowed"].append({"id": uid, "name": who, "added_at": tg.now(), "engine": None,
                                     "conversation": None, "last_seen": time.time()})
            s["pairing"] = None
            s["requests"] = [r for r in s["requests"] if r.get("id") != uid]
            save_settings(s)
            audit_log.record("whatsapp.paired", {"user": uid, "name": who})
            await CHANNEL.send(uid, "Connected to Mac Local AI OS. " + chat_channel.help_text("WhatsApp"))
            return

    user = allowed_user(s, uid)
    if not user:
        if not any(r.get("id") == uid for r in s["requests"]):
            s["requests"].append({"id": uid, "name": who, "at": tg.now(), "text": text[:120]})
            save_settings(s)
            audit_log.record("whatsapp.refused", {"user": uid, "name": who})
        if time.time() - _refused_at.get(uid, 0) > 600:
            _refused_at[uid] = time.time()
            await CHANNEL.send(uid, "This number is private. Ask its owner to allow you in Mac Local AI OS "
                                    "(App Integrations › WhatsApp).")
        return
    update_user(uid, last_seen=time.time())
    picture = None
    if kind == "image":
        try:
            picture = ("whatsapp-picture", await download((msg.get("image") or {}).get("id")))
        except WhatsAppError as exc:
            await CHANNEL.send(uid, f"Could not read the picture: {exc}")
            return
    elif kind != "text":
        await CHANNEL.send(uid, "Only text and pictures are supported. Please type your question.")
        return
    await chat_channel.serve(CHANNEL, user, s, uid, text, picture)
    STATE["handled"] += 1


async def _safe(msg, name):
    try:
        await handle(msg, name)
        STATE["last_ok"] = tg.now()
    except Exception as exc:  # noqa: BLE001
        STATE["last_error"] = str(exc)[:300]
        log.warning("whatsapp message failed: %s", exc)


# Meta calls the webhook from the internet: no login, it carries Meta's signature instead.
public = APIRouter(prefix="/api/v1/whatsapp", tags=["whatsapp"])


@public.get("/webhook")
async def verify(request: Request):
    q = request.query_params
    s = settings()
    if (q.get("hub.mode") == "subscribe" and s["verify_token"]
            and secrets.compare_digest(q.get("hub.verify_token") or "", s["verify_token"])):
        return PlainTextResponse(q.get("hub.challenge") or "")
    raise HTTPException(403, "Wrong verify token")


@public.post("/webhook")
async def webhook(request: Request):
    body = await request.body()
    if len(body) > MAX_BODY:
        raise HTTPException(413, "Too large")
    if not signature_ok(body, request.headers.get("x-hub-signature-256")):
        STATE["refused_signatures"] += 1
        raise HTTPException(401, "Bad signature")
    if not settings()["enabled"]:
        return {"ok": True}
    try:
        payload = json.loads(body)
    except ValueError:
        raise HTTPException(400, "Not JSON")
    for msg, name in messages_in(payload):
        task = asyncio.create_task(_safe(msg, name))
        _tasks.add(task)
        task.add_done_callback(_tasks.discard)
    return {"ok": True}                         # answer fast; Meta retries slow webhooks


# ---- notifications --------------------------------------------------------------------------

def notify_targets():
    s = settings()
    if not (s["enabled"] and s["notify"] and s["allowed"] and s["phone_number_id"]):
        return []
    # Outside the 24 h window WhatsApp only allows paid template messages: skip those people.
    return [u for u in s["allowed"] if u.get("notify", True) and time.time() - (u.get("last_seen") or 0) < WINDOW]


def send_notification(title, body, level):
    prefix = {"warning": "Warning: ", "error": "Error: ", "critical": "Critical: "}.get(level, "")
    text = f"{prefix}*{title}*\n{body}".strip()[:4000]
    s = settings()
    with httpx.Client(transport=None if transport is None else _SyncBridge(), timeout=20) as c:
        for u in notify_targets():
            r = c.post(f"{GRAPH}/{s['phone_number_id']}/messages", headers={"Authorization": f"Bearer {token()}"},
                       json={"messaging_product": "whatsapp", "to": u["id"], "type": "text",
                             "text": {"body": text, "preview_url": False}})
            if r.status_code >= 400:
                raise RuntimeError(f"WhatsApp answered HTTP {r.status_code}")


class _SyncBridge(httpx.BaseTransport):
    def handle_request(self, request):
        return transport.handler(request)


# ---- API (app only) ------------------------------------------------------------------------------

def _authorize(request: Request):
    from app.services.model_operations import authorize
    return authorize(request)


router = APIRouter(prefix="/api/v1/whatsapp", tags=["whatsapp"], dependencies=[Depends(_authorize)])


def _admin(request: Request):
    if (getattr(request.state, "principal", None) or {}).get("role", "admin") != "admin":
        raise HTTPException(403, "Only an admin can change the WhatsApp connection")


def view():
    s = settings()
    p = s["pairing"]
    pairing = None
    if p and time.time() < p.get("expires", 0) and s["number"]:
        pairing = {"code": p["code"], "message": f"pair {p['code']}", "expires_in": int(p["expires"] - time.time())}
    now = time.time()
    return {"configured": bool(token()) and bool(s["number"]), "has_app_secret": bool(app_secret()),
            "enabled": s["enabled"], "number": s["number"], "phone_number_id": s["phone_number_id"],
            "webhook_url": webhook_url(), "verify_token": s["verify_token"] or None,
            "engine": s["engine"], "masking": s["masking"], "notify": s["notify"],
            "allowed": [{**{k: u.get(k) for k in ("id", "name", "added_at", "engine")},
                         "in_window": now - (u.get("last_seen") or 0) < WINDOW} for u in s["allowed"]],
            "requests": s["requests"], "pairing": pairing, "state": dict(STATE)}


@router.get("")
async def get_whatsapp(request: Request):
    _admin(request)
    return view()


class ConnectBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    phone_number_id: str = Field(pattern=r"^\d{5,30}$")
    token: str = Field(min_length=40, max_length=600, pattern=r"^[A-Za-z0-9_-]+$")
    app_secret: str = Field(pattern=r"^[a-f0-9]{32}$")


def _store(name, value, description):
    from app.services import vault
    vault.put_secret(name, value)
    meta = vault.load_meta()
    entry = meta.get(name, {"created_at": vault.now()})
    entry.update(masked=vault.mask(value), updated_at=vault.now(), description=description)
    meta[name] = entry
    vault.save_meta(meta)


@router.put("/connect")
async def connect(body: ConnectBody, request: Request):
    _admin(request)
    tok = body.token.strip()
    try:
        info = await call("GET", f"/{body.phone_number_id}?fields=display_phone_number,verified_name", tok)
    except WhatsAppError as exc:
        raise HTTPException(422, f"WhatsApp did not accept the token or phone number ID: {exc}")
    if TOKEN is None:
        _store(SECRET, tok, "WhatsApp Cloud API access token")
        _store(APP_SECRET, body.app_secret, "WhatsApp app secret (webhook signatures)")
    s = settings()
    change(phone_number_id=body.phone_number_id, enabled=True, pairing=None,
           verify_token=s["verify_token"] or secrets.token_urlsafe(24),
           number={"display": info.get("display_phone_number"), "name": info.get("verified_name")})
    audit_log.record("whatsapp.connected", {"number": info.get("display_phone_number")})
    return view()


@router.delete("/connect")
async def disconnect(request: Request):
    _admin(request)
    if TOKEN is None:
        from app.services import vault
        meta = vault.load_meta()
        for name in (SECRET, APP_SECRET):
            vault.delete_secret(name)
            meta.pop(name, None)
        vault.save_meta(meta)
    change(number=None, phone_number_id="", enabled=False, pairing=None, verify_token="")
    audit_log.record("whatsapp.removed", {})
    return view()


class SettingsBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    enabled: bool | None = None
    engine: str | None = Field(default=None, max_length=60, pattern=r"^(auto|splash|claude_code|codex|antigravity|grok|conn:[a-z0-9][a-z0-9_-]{0,39})$")
    masking: str | None = Field(default=None, pattern=r"^(default|off|full)$")
    notify: bool | None = None


@router.put("/settings")
async def put_settings(body: SettingsBody, request: Request):
    _admin(request)
    fields = {k: v for k, v in body.model_dump().items() if v is not None}
    if fields.get("enabled") and not settings()["number"]:
        raise HTTPException(409, "Connect WhatsApp first")
    change(**fields)
    audit_log.record("whatsapp.settings", fields)
    return view()


@router.post("/pair")
async def pair(request: Request):
    _admin(request)
    if not settings()["number"]:
        raise HTTPException(409, "Connect WhatsApp first")
    change(pairing={"code": f"{secrets.randbelow(10**8):08d}", "expires": time.time() + PAIR_MINUTES * 60}, enabled=True)
    return view()


class UserBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: str = Field(min_length=6, max_length=30)
    name: str | None = Field(default=None, max_length=60)


@router.post("/allow")
async def allow(body: UserBody, request: Request):
    _admin(request)
    uid = digits(body.id)
    if not uid:
        raise HTTPException(422, "Enter the phone number with country code, e.g. +48 600 100 200")
    s = settings()
    req = next((r for r in s["requests"] if r.get("id") == uid), None)
    if not allowed_user(s, uid):
        s["allowed"].append({"id": uid, "name": (body.name or "").strip() or (req or {}).get("name") or uid,
                             "added_at": tg.now(), "engine": None, "conversation": None, "last_seen": None})
    s["requests"] = [r for r in s["requests"] if r.get("id") != uid]
    save_settings(s)
    audit_log.record("whatsapp.allowed", {"user": uid})
    return view()


@router.delete("/requests/{uid}")
async def dismiss(uid: str, request: Request):
    _admin(request)
    s = settings()
    s["requests"] = [r for r in s["requests"] if r.get("id") != uid]
    save_settings(s)
    return view()


@router.delete("/allowed/{uid}")
async def remove_user(uid: str, request: Request):
    _admin(request)
    s = settings()
    s["allowed"] = [u for u in s["allowed"] if u["id"] != uid]
    save_settings(s)
    audit_log.record("whatsapp.removed_user", {"user": uid})
    return view()


@router.post("/test")
async def test(request: Request):
    _admin(request)
    targets = [u for u in settings()["allowed"] if time.time() - (u.get("last_seen") or 0) < WINDOW]
    if not targets:
        raise HTTPException(409, "WhatsApp allows messages only to people who wrote in the last 24 hours. "
                                 "Send the number any message from your phone first.")
    for u in targets:
        try:
            await send_text(u["id"], "Test message from Mac Local AI OS.")
        except WhatsAppError as exc:
            raise HTTPException(502, f"WhatsApp: {exc}")
    return {"sent": len(targets)}
