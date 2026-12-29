"""iMessage: talk to Mac Local AI OS from your iPhone through the Messages app.

The Mac's Messages app must be signed in with an Apple ID. You text that
Apple ID (phone number or email) from your phone, and the app answers from
it. Best with a separate Apple ID for the Mac, so your own chats never mix.

How it works, all on this Mac:
* new messages are read from Messages' own database
  (~/Library/Messages/chat.db, read only); that needs Full Disk Access for
  the program that runs this app;
* answers are sent with AppleScript (macOS asks once to let this app
  control Messages); the text is passed as an argument, never inside the script;
* only direct chats with people on the allowlist are answered; group chats
  are ignored, and strangers get no answer at all (it is your own account),
  they only show up under "Asked for access". You add yourself by texting
  "pair <code>" (code shown in the app, valid 10 minutes) or by typing the
  number/email in the app.
"""
import asyncio
import json
import logging
import os
import re
import secrets
import sqlite3
import subprocess
import sys
import time
from pathlib import Path

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field

from app.core.config import DATA_DIR
from app.services import audit_log, chat_channel
from app.services import telegram as tg

log = logging.getLogger(__name__)
SETTINGS_FILE = DATA_DIR / "imessage.json"
DB_PATH = Path.home() / "Library" / "Messages" / "chat.db"
PAIR_MINUTES = 10
POLL_SECONDS = 3
MAX_AGE = 600                  # messages older than 10 minutes (app was off) are not answered
MAX_PICTURE = 20 * 1024 * 1024
APPLE_EPOCH = 978307200        # 2001-01-01 in Unix time
RUN = None                     # tests: fake osascript runner(args) -> (returncode, stderr)
SUPPORTED = sys.platform == "darwin"
STATE = {"running": False, "last_ok": None, "last_error": None, "handled": 0}

SEND_SCRIPT = """on run argv
  set theHandle to item 1 of argv
  set theText to item 2 of argv
  tell application "Messages"
    set theAccount to 1st account whose service type = iMessage
    send theText to participant theHandle of theAccount
  end tell
end run"""
_refused = {}


def normalize(handle):
    """Phone numbers keep + and digits; emails are lower case. None when it is neither."""
    h = (handle or "").strip()
    if "@" in h:
        h = h.lower()
        return h if re.fullmatch(r"[^@\s]{1,64}@[^@\s]{1,190}\.[a-z]{2,}", h) else None
    digits = re.sub(r"[\s().-]", "", h)
    return digits if re.fullmatch(r"\+?\d{6,16}", digits) else None


# ---- settings --------------------------------------------------------------------------

def settings():
    try:
        raw = json.loads(SETTINGS_FILE.read_text())
        raw = raw if isinstance(raw, dict) else {}
    except (OSError, ValueError):
        raw = {}
    allowed = [u for u in raw.get("allowed") or [] if isinstance(u, dict) and normalize(u.get("id"))]
    return {
        "enabled": raw.get("enabled") is True,
        "engine": str(raw.get("engine") or "auto")[:60],
        "masking": raw.get("masking") if raw.get("masking") in ("default", "off", "full") else "default",
        "notify": raw.get("notify", True) is not False,
        "allowed": allowed,
        "requests": [r for r in raw.get("requests") or [] if isinstance(r, dict)][-20:],
        "pairing": raw.get("pairing") if isinstance(raw.get("pairing"), dict) else None,
        "last_rowid": raw.get("last_rowid") if isinstance(raw.get("last_rowid"), int) else None,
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


def allowed_user(s, handle):
    return next((u for u in s["allowed"] if u["id"] == handle), None)


def update_user(uid, **fields):
    s = settings()
    for u in s["allowed"]:
        if u["id"] == uid:
            u.update(fields)
    save_settings(s)


# ---- Messages database --------------------------------------------------------------------

def decode_body(blob):
    """Text of a message stored only as attributedBody (NSAttributedString typedstream)."""
    if not blob:
        return ""
    blob = bytes(blob)
    i = blob.find(b"NSString")
    if i < 0:
        return ""
    j = blob.find(b"+", i + 8, i + 20)
    if j < 0:
        return ""
    i = j + 1
    if i >= len(blob):
        return ""
    n = blob[i]
    i += 1
    if n == 0x81:
        n, i = int.from_bytes(blob[i:i + 2], "little"), i + 2
    elif n == 0x82:
        n, i = int.from_bytes(blob[i:i + 4], "little"), i + 4
    return blob[i:i + n].decode("utf-8", "replace")


def _connect():
    return sqlite3.connect(f"file:{DB_PATH}?mode=ro", uri=True, timeout=5)


def access_problem(exc):
    text = str(exc).lower()
    if "unable to open" in text or "authorization denied" in text or "not authorized" in text:
        return ("Mac Local AI OS cannot read your messages yet. Give Full Disk Access to the program that runs it "
                f"({sys.executable}, or Terminal if you start it there) in System Settings › Privacy & Security "
                "› Full Disk Access, then restart the app.")
    return f"Could not read the Messages database: {exc}"[:300]


def latest_rowid():
    with _connect() as db:
        return db.execute("SELECT COALESCE(MAX(ROWID), 0) FROM message").fetchone()[0]


def _when(apple_date):
    d = apple_date or 0
    if d > 10**12:          # nanoseconds since 2001 (macOS 10.13+)
        d = d / 1e9
    return APPLE_EPOCH + d


def new_messages(after):
    """Incoming messages in direct chats after ROWID `after` -> list of dicts."""
    with _connect() as db:
        db.row_factory = sqlite3.Row
        rows = db.execute(
            "SELECT m.ROWID AS rowid, m.text, m.attributedBody AS body, m.date, h.id AS handle, "
            "       m.cache_has_attachments AS has_files, "
            "       (SELECT c.style FROM chat_message_join j JOIN chat c ON c.ROWID = j.chat_id "
            "         WHERE j.message_id = m.ROWID LIMIT 1) AS style "
            "FROM message m JOIN handle h ON h.ROWID = m.handle_id "
            "WHERE m.ROWID > ? AND m.is_from_me = 0 ORDER BY m.ROWID LIMIT 50", (after,)).fetchall()
        out = []
        for r in rows:
            pictures = []
            if r["has_files"]:
                pictures = [dict(a) for a in db.execute(
                    "SELECT a.filename, a.mime_type, a.total_bytes FROM message_attachment_join j "
                    "JOIN attachment a ON a.ROWID = j.attachment_id WHERE j.message_id = ?", (r["rowid"],))]
            out.append({"rowid": r["rowid"], "handle": r["handle"], "group": r["style"] == 43,
                        "text": (r["text"] or decode_body(r["body"]) or "").replace("\ufffc", "").strip(),
                        "at": _when(r["date"]),
                        "pictures": [p for p in pictures if str(p.get("mime_type") or "").startswith("image/")]})
        return out


def read_picture(att):
    path = Path(os.path.expanduser(str(att.get("filename") or "")))
    root = (Path.home() / "Library" / "Messages" / "Attachments").resolve()
    try:
        real = path.resolve()
        if root not in real.parents or real.stat().st_size > MAX_PICTURE:
            return None
        return real.name, real.read_bytes()
    except OSError:
        return None


# ---- sending ---------------------------------------------------------------------------------

def _osascript(handle, text):
    args = ["/usr/bin/osascript", "-e", SEND_SCRIPT, handle, text]
    if RUN is not None:
        return RUN(args)
    try:
        r = subprocess.run(args, capture_output=True, text=True, timeout=30)
    except (OSError, subprocess.SubprocessError) as exc:
        return 1, str(exc)
    return r.returncode, r.stderr


def send_sync(handle, text):
    code, err = _osascript(handle, text)
    if code != 0:
        if "-1743" in (err or "") or "not allowed" in (err or "").lower():
            raise RuntimeError("macOS did not allow this app to control Messages (System Settings › "
                               "Privacy & Security › Automation)")
        raise RuntimeError(f"Messages could not send: {(err or '').strip()[:200]}")


class IMessage(chat_channel.Channel):
    name = "iMessage"
    source = "imessage"
    max_len = 3000

    async def send_raw(self, to, text):
        await asyncio.to_thread(send_sync, to, text)

    def update_user(self, uid, **fields):
        update_user(uid, **fields)


CHANNEL = IMessage()


# ---- incoming ------------------------------------------------------------------------------

async def handle(msg):
    if msg["group"]:
        return
    handle_id = normalize(msg["handle"])
    if not handle_id:
        return
    s = settings()
    text = msg["text"]
    low = text.lower()
    if low.startswith("pair "):
        code = text.split(maxsplit=1)[1].strip()
        p = s["pairing"]
        if p and secrets.compare_digest(code, str(p.get("code"))) and time.time() < p.get("expires", 0):
            if not allowed_user(s, handle_id):
                s["allowed"].append({"id": handle_id, "name": handle_id, "added_at": tg.now(),
                                     "engine": None, "conversation": None})
            s["pairing"] = None
            s["requests"] = [r for r in s["requests"] if r.get("id") != handle_id]
            save_settings(s)
            audit_log.record("imessage.paired", {"user": handle_id})
            await CHANNEL.send(handle_id, "Connected to Mac Local AI OS. " + chat_channel.help_text("iMessage"))
            return
    user = allowed_user(s, handle_id)
    if not user:
        # Your own Apple ID: strangers are never answered, only listed in the app.
        if not any(r.get("id") == handle_id for r in s["requests"]):
            s["requests"].append({"id": handle_id, "name": handle_id, "at": tg.now(), "text": text[:120]})
            save_settings(s)
            audit_log.record("imessage.refused", {"user": handle_id})
        return
    picture = None
    if msg["pictures"]:
        picture = await asyncio.to_thread(read_picture, msg["pictures"][0])
        if picture is None and not text:
            await CHANNEL.send(handle_id, "Could not read that picture. Please type your question.")
            return
    await chat_channel.serve(CHANNEL, user, s, handle_id, text, picture)
    STATE["handled"] += 1


async def poll_once():
    s = settings()
    after = s["last_rowid"]
    if after is None:                     # first start: never answer old messages
        change(last_rowid=await asyncio.to_thread(latest_rowid))
        return 0
    msgs = await asyncio.to_thread(new_messages, after)
    if not msgs:
        return 0
    change(last_rowid=msgs[-1]["rowid"])
    for m in msgs:
        if time.time() - m["at"] > MAX_AGE:
            continue
        try:
            await handle(m)
        except Exception as exc:  # noqa: BLE001
            STATE["last_error"] = str(exc)[:300]
            log.warning("imessage message failed: %s", exc)
    return len(msgs)


async def run_forever():
    while True:
        s = settings()
        if not (SUPPORTED and s["enabled"]):
            STATE["running"] = False
            await asyncio.sleep(5)
            continue
        STATE["running"] = True
        try:
            await poll_once()
            STATE.update(last_ok=tg.now(), last_error=None)
        except sqlite3.Error as exc:
            STATE["last_error"] = access_problem(exc)
            await asyncio.sleep(25)
        except asyncio.CancelledError:
            STATE["running"] = False
            raise
        except Exception as exc:  # noqa: BLE001
            STATE["last_error"] = f"{type(exc).__name__}: {exc}"[:300]
        await asyncio.sleep(POLL_SECONDS)


# ---- notifications ----------------------------------------------------------------------------

def notify_targets():
    s = settings()
    if not (SUPPORTED and s["enabled"] and s["notify"] and s["allowed"]):
        return []
    return [u for u in s["allowed"] if u.get("notify", True)]


def send_notification(title, body, level):
    prefix = {"warning": "Warning: ", "error": "Error: ", "critical": "Critical: "}.get(level, "")
    text = f"{prefix}{title}\n{body}".strip()[:3000]
    for u in notify_targets():
        send_sync(u["id"], text)


# ---- API --------------------------------------------------------------------------------------

def _authorize(request: Request):
    from app.services.model_operations import authorize
    return authorize(request)


router = APIRouter(prefix="/api/v1/imessage", tags=["imessage"], dependencies=[Depends(_authorize)])


def _admin(request: Request):
    if (getattr(request.state, "principal", None) or {}).get("role", "admin") != "admin":
        raise HTTPException(403, "Only an admin can change the iMessage connection")


def view():
    s = settings()
    p = s["pairing"]
    pairing = None
    if p and time.time() < p.get("expires", 0):
        pairing = {"code": p["code"], "message": f"pair {p['code']}", "expires_in": int(p["expires"] - time.time())}
    return {"supported": SUPPORTED, "enabled": s["enabled"], "engine": s["engine"], "masking": s["masking"],
            "notify": s["notify"],
            "allowed": [{k: u.get(k) for k in ("id", "name", "added_at", "engine")} for u in s["allowed"]],
            "requests": s["requests"], "pairing": pairing,
            "state": {**STATE, "running": STATE["running"] and s["enabled"]}}


@router.get("")
async def get_imessage(request: Request):
    _admin(request)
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
    if fields.get("enabled") and not SUPPORTED:
        raise HTTPException(409, "iMessage works only on a Mac")
    if fields.get("enabled"):
        fields["last_rowid"] = None          # start from now, not from old messages
        STATE["last_error"] = None
    change(**fields)
    audit_log.record("imessage.settings", {k: v for k, v in fields.items() if k != "last_rowid"})
    return view()


@router.post("/pair")
async def pair(request: Request):
    _admin(request)
    if not SUPPORTED:
        raise HTTPException(409, "iMessage works only on a Mac")
    s = settings()
    fields = {"pairing": {"code": f"{secrets.randbelow(10**8):08d}", "expires": time.time() + PAIR_MINUTES * 60}}
    if not s["enabled"]:
        fields.update(enabled=True, last_rowid=None)
    change(**fields)
    return view()


class UserBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: str = Field(min_length=6, max_length=254)
    name: str | None = Field(default=None, max_length=60)


@router.post("/allow")
async def allow(body: UserBody, request: Request):
    """Allow a phone number or email (typed in, or from "Asked for access")."""
    _admin(request)
    handle_id = normalize(body.id)
    if not handle_id or not (handle_id.startswith("+") or "@" in handle_id):
        raise HTTPException(422, "Enter a phone number with country code (+48...) or an Apple ID email")
    s = settings()
    if not allowed_user(s, handle_id):
        s["allowed"].append({"id": handle_id, "name": (body.name or "").strip() or handle_id, "added_at": tg.now(),
                             "engine": None, "conversation": None})
    s["requests"] = [r for r in s["requests"] if r.get("id") != handle_id]
    save_settings(s)
    audit_log.record("imessage.allowed", {"user": handle_id})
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
    audit_log.record("imessage.removed_user", {"user": uid})
    return view()


@router.post("/test")
async def test(request: Request):
    _admin(request)
    s = settings()
    if not s["allowed"]:
        raise HTTPException(409, "Nobody is connected yet")
    try:
        await asyncio.to_thread(lambda: [send_sync(u["id"], "Test message from Mac Local AI OS.") for u in s["allowed"]])
    except RuntimeError as exc:
        raise HTTPException(502, str(exc))
    return {"sent": len(s["allowed"])}
