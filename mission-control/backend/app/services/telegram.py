"""Telegram: talk to Mac Local AI OS from your phone through your own bot.

You create a bot with @BotFather and paste its token here (it is kept in
the API Vault / Keychain as "telegram-bot"). The app then asks Telegram for
new messages (long polling), so no port is opened and nothing needs to be
reachable from the internet.

Only people on the allowlist get answers. You add yourself with a one-time
pairing link (valid 10 minutes); anybody else gets a polite "this bot is
private" plus their Telegram ID, and shows up under "Asked for access" in the
app, where you can allow them.

What allowed people can do:
* chat with the engine picked here (Auto by default); every chat is saved as
  a conversation "Telegram: ..." in Ask AI and goes through the same rules as
  the app (secret masking for cloud engines, live web answers, pictures);
* send voice messages: Whisper on this Mac writes them down, then they are
  answered like typed ones;
* /agent <task> gives a task to the Supervisor and reports back when done;
  approvals still happen only in the app;
* /status, /new, /engine, /help;
* the app's notifications (alerts, approvals, workflow results) can go there.
"""
import asyncio
import html
import json
import logging
import os
import re
import secrets
import time
from datetime import datetime, timezone

import httpx
from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field

from app.core.config import DATA_DIR
from app.services import audit_log

log = logging.getLogger(__name__)
API = "https://api.telegram.org"
SETTINGS_FILE = DATA_DIR / "telegram.json"
SECRET = "telegram-bot"
TOKEN_RE = re.compile(r"^\d{5,12}:[A-Za-z0-9_-]{30,60}$")
MAX_LEN = 3900                 # Telegram allows 4096 characters per message
PAIR_MINUTES = 10
MAX_PICTURE = 20 * 1024 * 1024
transport = None               # tests inject an httpx.MockTransport
TOKEN = None                   # tests: a fake token instead of the Keychain
TG_PROMPT = ("You are answering in Telegram on the user's phone. Keep answers short and clear. "
             "Simple Markdown (bold, lists, code) is fine; avoid tables and long code unless asked.")

STATE = {"running": False, "last_ok": None, "last_error": None, "handled": 0}
_user_locks = {}
_refused_at = {}
_tasks = set()


class TelegramError(Exception):
    def __init__(self, message, code=None):
        super().__init__(message)
        self.code = code


def now():
    return datetime.now(timezone.utc).isoformat()


# ---- settings --------------------------------------------------------------------

def settings():
    try:
        raw = json.loads(SETTINGS_FILE.read_text())
        raw = raw if isinstance(raw, dict) else {}
    except (OSError, ValueError):
        raw = {}
    allowed = [u for u in raw.get("allowed") or [] if isinstance(u, dict) and isinstance(u.get("id"), int)]
    return {
        "enabled": raw.get("enabled") is True,
        "bot": raw.get("bot") if isinstance(raw.get("bot"), dict) else None,
        "engine": str(raw.get("engine") or "auto")[:60],
        "masking": raw.get("masking") if raw.get("masking") in ("default", "off", "full") else "default",
        "notify": raw.get("notify", True) is not False,
        "allowed": allowed,
        "requests": [r for r in raw.get("requests") or [] if isinstance(r, dict)][-20:],
        "pairing": raw.get("pairing") if isinstance(raw.get("pairing"), dict) else None,
        "offset": int(raw.get("offset") or 0),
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


def allowed_user(s, uid):
    return next((u for u in s["allowed"] if u["id"] == uid), None)


def update_user(uid, **fields):
    s = settings()
    for u in s["allowed"]:
        if u["id"] == uid:
            u.update(fields)
    save_settings(s)


def display_name(user):
    name = " ".join(x for x in (user.get("first_name"), user.get("last_name")) if x) or user.get("username") or str(user.get("id"))
    return name[:60]


# ---- Bot API ---------------------------------------------------------------------

def _client(timeout=30):
    return httpx.AsyncClient(transport=transport, timeout=httpx.Timeout(timeout, connect=10))


async def call(method, tok=None, http_timeout=30, **params):
    tok = tok or token()
    if not tok:
        raise TelegramError("No bot token saved")
    try:
        async with _client(http_timeout) as c:
            r = await c.post(f"{API}/bot{tok}/{method}", json=params)
    except httpx.HTTPError as exc:          # the URL holds the token: never show it
        raise TelegramError(f"Telegram is not reachable ({type(exc).__name__})")
    try:
        data = r.json()
    except ValueError:
        raise TelegramError(f"Telegram answered HTTP {r.status_code}", r.status_code)
    if not data.get("ok"):
        raise TelegramError(str(data.get("description") or f"HTTP {r.status_code}")[:300], data.get("error_code"))
    return data.get("result")


async def download(file_id):
    info = await call("getFile", file_id=file_id)
    path = info.get("file_path") or ""
    if not path or (info.get("file_size") or 0) > MAX_PICTURE:
        raise TelegramError("The file is too large (max 20 MB)")
    async with _client(60) as c:
        r = await c.get(f"{API}/file/bot{token()}/{path}")
    if r.status_code != 200:
        raise TelegramError("Could not download the file from Telegram")
    return r.content


# ---- formatting -----------------------------------------------------------------

def to_html(md):
    """Markdown from the model -> Telegram's small HTML subset."""
    parts = re.split(r"```[a-zA-Z0-9_+-]*\n?(.*?)```", md, flags=re.S)
    out = []
    for i, part in enumerate(parts):
        if i % 2:
            out.append("<pre>" + html.escape(part.rstrip()) + "</pre>")
            continue
        # Code is set aside first: a * in `config.*` is not the start of italics
        # (crossed tags make Telegram refuse the formatting of the whole message).
        codes = []

        def keep(m):
            codes.append(f"<code>{m.group(1)}</code>")
            return f"\x00{len(codes) - 1}\x00"

        t = html.escape(part.replace("\x00", ""), quote=False)
        t = re.sub(r"`([^`\n]+)`", keep, t)
        t = re.sub(r"\*\*([^*\n]+)\*\*", r"<b>\1</b>", t)
        t = re.sub(r"(?<![\w*.])\*(?!\s)([^*\n<>]+)(?<!\s)\*(?![\w*])", r"<i>\1</i>", t)
        t = re.sub(r"\[([^\]\n]+)\]\((https?://[^)\s]+)\)",
                   lambda m: f'<a href="{html.escape(m.group(2), quote=True)}">{m.group(1)}</a>', t)
        t = re.sub(r"^\s{0,3}#{1,6}\s+(.+)$", r"<b>\1</b>", t, flags=re.M)
        t = re.sub(r"^(\s*)[-*+]\s+", r"\1• ", t, flags=re.M)
        t = re.sub(r"\x00(\d+)\x00", lambda m: codes[int(m.group(1))], t)
        out.append(t)
    return "".join(out)


def chunks(text, limit=MAX_LEN):
    """Split on paragraphs (never inside a code block) to fit Telegram's limit."""
    text = text.strip() or "…"
    pieces, cur, fence = [], "", False
    for para in re.split(r"(\n\n)", text):
        if len(cur) + len(para) > limit and cur and not fence:
            pieces.append(cur)
            cur = ""
        cur += para
        fence = cur.count("```") % 2 == 1
    if cur.strip():
        pieces.append(cur)
    out = []
    for p in pieces:                       # one paragraph longer than the limit
        while len(p) > limit:
            cut = p.rfind("\n", 0, limit)
            cut = cut if cut > limit // 2 else limit
            out.append(p[:cut])
            p = p[cut:]
        if p.strip():
            out.append(p)
    return [p.strip("\n") for p in out if p.strip()]


async def send(chat_id, text, markdown=True, **extra):
    for piece in chunks(text):
        if markdown:
            try:
                await call("sendMessage", chat_id=chat_id, text=to_html(piece), parse_mode="HTML",
                           disable_web_page_preview=True, **extra)
                continue
            except TelegramError as exc:
                if "parse" not in str(exc).lower() and "entit" not in str(exc).lower():
                    raise
        await call("sendMessage", chat_id=chat_id, text=piece, disable_web_page_preview=True, **extra)


async def typing(chat_id, stop):
    while not stop.is_set():
        try:
            await call("sendChatAction", chat_id=chat_id, action="typing", http_timeout=10)
        except TelegramError:
            pass
        try:
            await asyncio.wait_for(stop.wait(), 4.5)
        except asyncio.TimeoutError:
            pass


# ---- talking to the app ------------------------------------------------------------

async def engines():
    from app.services.router_api import engines as list_engines
    return await list_engines()


async def answer(user, text, engine, masking, channel="Telegram", remember=None, prompt=TG_PROMPT):
    """Run one chat turn through the gateway (same path as Ask AI) -> answer text.

    Discord reuses this with its own channel name, prompt and remember(conv)."""
    from app.services import ai_gateway as gw
    from app.services.conversations import ConversationCreate, create_conversation

    async def ensure_conv(force_new=False):
        conv = None if force_new else user.get("conversation")
        if not conv:
            c = await create_conversation(ConversationCreate(
                title=(f"{channel}: " + (text.strip().splitlines() or ["chat"])[0])[:80],
                model="auto" if engine == "auto" else engine))
            conv = c["id"]
            user["conversation"] = conv
            if remember:
                remember(conv)
            else:
                update_user(user["id"], conversation=conv)
        return conv

    for attempt in (1, 2):
        conv = await ensure_conv(force_new=attempt == 2)
        body = gw.ChatRequest(provider=engine, conversation_id=conv, stream=True, masking=masking,
                              messages=[{"role": "user", "content": text}], system_prompt=prompt,
                              max_tokens=4096, temperature=0.6, frequency_penalty=0.1)
        try:
            resp = await gw.chat(body)
            break
        except HTTPException as exc:
            if exc.status_code == 404 and attempt == 1:      # the conversation was deleted in Ask AI
                continue
            raise
    if isinstance(resp, dict):
        return ((resp.get("choices") or [{}])[0].get("message") or {}).get("content") or ""
    answer_text, buf, error = "", "", None
    async for chunk in resp.body_iterator:
        buf += chunk.decode() if isinstance(chunk, bytes) else chunk
        buf = buf.replace("\r\n", "\n")
        while "\n\n" in buf:
            block, buf = buf.split("\n\n", 1)
            lines = block.split("\n")
            ev = next((ln[6:].strip() for ln in lines if ln.startswith("event:")), None)
            payload = "\n".join(ln[5:].lstrip() for ln in lines if ln.startswith("data:"))
            if not payload or payload == "[DONE]":
                continue
            try:
                obj = json.loads(payload)
            except ValueError:
                continue
            if ev == "gateway_error":
                error = obj.get("error") or "The engine stopped with an error"
                continue
            if ev:
                continue
            for ch in obj.get("choices") or []:
                d = (ch.get("delta") or {}).get("content")
                if d:
                    answer_text += d
    if not answer_text.strip() and error:
        raise TelegramError(error)
    return answer_text


async def agent_task(user, chat_id, text):
    from app.agents import store, tools
    from app.agents.runtime import events, runtime
    agent = store.get_agent("supervisor")
    if not agent or not agent.get("enabled"):
        await send(chat_id, "The Supervisor agent is switched off in the app.", markdown=False)
        return
    t = store.create_task("supervisor", text, workspace=str(tools.default_workspace("supervisor")),
                          created_by=f"telegram:{user['name']}")
    audit_log.record("agent.task", {"task": t["id"], "agent": "supervisor", "by": f"telegram:{user['name']}"})
    events.publish("task", task_id=t["id"], agent_id="supervisor", status="queued", title=t["title"], parent_id=None)
    runtime.notify()
    await send(chat_id, f"🧭 The Supervisor got the task “{t['title']}”. I will write here when it is done.", markdown=False)
    told_wait = False
    deadline = time.monotonic() + 3 * 3600
    while time.monotonic() < deadline:
        await asyncio.sleep(5)
        cur = store.get_task(t["id"]) or {}
        status = cur.get("status")
        if status == "waiting_approval" and not told_wait:
            told_wait = True
            await send(chat_id, "⏳ The task waits for your OK in Approvals in the app." + link("Approvals"), markdown=False)
        if status in ("completed", "failed", "cancelled"):
            if status == "completed":
                await send(chat_id, "✅ " + (cur.get("result") or "Done."))
            else:
                await send(chat_id, f"⚠️ The task {status}: {cur.get('error') or ''}".strip(), markdown=False)
            return
    await send(chat_id, "The task is still running; see Activity & Runs in the app.", markdown=False)


def link(page):
    try:
        from app.services import remote_access
        url = remote_access.settings().get("app_url") or ""
    except Exception:  # noqa: BLE001
        url = ""
    return f"\n{url}" if url.startswith("https://") else ""


def mac_status():
    import psutil
    mem = psutil.virtual_memory()
    lines = [f"🖥 CPU {psutil.cpu_percent(interval=0.3):.0f}% · memory {mem.percent:.0f}% used "
             f"({mem.used / 2**30:.0f} of {mem.total / 2**30:.0f} GB)",
             f"⏱ up {int((time.time() - psutil.boot_time()) // 3600)} h"]
    try:
        from app.agents import store
        waiting = len(store.list_approvals(status="pending"))
        lines.append(f"🛡 {waiting} waiting for your OK" if waiting else "🛡 nothing waiting for your OK")
    except Exception:  # noqa: BLE001
        pass
    return "\n".join(lines)


HELP = ("Mac Local AI OS on Telegram\n\n"
        "Just write: I answer with the engine set for you (Auto picks the best one).\n"
        "/agent <task> - give a task to the Supervisor, I report back here\n"
        "/engine - show or change the engine (/engine 2)\n"
        "/new - start a new conversation\n"
        "/status - how the Mac is doing\n"
        "Voice messages work too, and pictures (with an engine that can see them). Approvals happen only in the app.")


# ---- incoming messages ----------------------------------------------------------------

async def handle(update):
    msg = update.get("message")
    if not isinstance(msg, dict):
        return
    chat = msg.get("chat") or {}
    sender = msg.get("from") or {}
    uid = sender.get("id")
    if chat.get("type") != "private" or not isinstance(uid, int) or sender.get("is_bot"):
        return
    chat_id = chat["id"]
    text = (msg.get("text") or msg.get("caption") or "").strip()
    s = settings()

    if text.startswith("/start"):
        code = text.split(maxsplit=1)[1].strip() if len(text.split()) > 1 else ""
        p = s["pairing"]
        if code and p and secrets.compare_digest(code, str(p.get("code"))) and time.time() < p.get("expires", 0):
            if not allowed_user(s, uid):
                s["allowed"].append({"id": uid, "name": display_name(sender), "username": sender.get("username"),
                                     "added_at": now(), "engine": None, "conversation": None})
            s["pairing"] = None
            s["requests"] = [r for r in s["requests"] if r.get("id") != uid]
            save_settings(s)
            audit_log.record("telegram.paired", {"user": uid, "name": display_name(sender)})
            await send(chat_id, "✅ Connected to Mac Local AI OS. " + HELP, markdown=False)
            return

    user = allowed_user(s, uid)
    if not user:
        if not any(r.get("id") == uid for r in s["requests"]):
            s["requests"].append({"id": uid, "name": display_name(sender), "username": sender.get("username"),
                                  "at": now(), "text": text[:120]})
            save_settings(s)
            audit_log.record("telegram.refused", {"user": uid, "name": display_name(sender)})
        if time.time() - _refused_at.get(uid, 0) > 600:
            _refused_at[uid] = time.time()
            await send(chat_id, "🔒 This bot is private. Ask its owner to allow you in Mac Local AI OS "
                       f"(App Integrations › Telegram). Your Telegram ID: {uid}", markdown=False)
        return

    lock = _user_locks.setdefault(uid, asyncio.Lock())
    async with lock:
        await serve(user, s, chat_id, msg, text)


async def heard(chat_id, note):
    """A voice message -> its text (Whisper on this Mac), shown back to the user. None = already explained."""
    from app.services import voice
    if not voice.status()["ready"]:
        await send(chat_id, "🎙 Speech recognition is not installed yet. Install it in the app under "
                   "Settings › Add-ons, then send the message again.", markdown=False)
        return None
    if (note.get("duration") or 0) > voice.MAX_SECONDS:
        await send(chat_id, f"🎙 That is too long. I can listen to at most {voice.MAX_SECONDS // 60} minutes.", markdown=False)
        return None
    stop = asyncio.Event()
    typer = asyncio.create_task(typing(chat_id, stop))
    try:
        text = (await voice.transcribe(await download(note["file_id"])))["text"]
    except (TelegramError, HTTPException) as exc:
        reason = exc.detail if isinstance(exc, HTTPException) else exc
        log.warning("telegram voice message failed: %s", reason)
        await send(chat_id, f"🎙 Could not read the voice message: {reason}", markdown=False)
        return None
    finally:
        stop.set()
        await typer
    if not text:
        await send(chat_id, "🎙 I heard no words in that message. Please try again.", markdown=False)
        return None
    await send(chat_id, f"🎙 “{text}”", markdown=False)
    return text


async def serve(user, s, chat_id, msg, text):
    cmd, _, rest = text.partition(" ") if text.startswith("/") else ("", "", "")
    cmd = cmd.split("@")[0].lower()
    if cmd in ("/start", "/help"):
        await send(chat_id, HELP, markdown=False)
        return
    if cmd == "/new":
        update_user(user["id"], conversation=None)
        await send(chat_id, "🆕 New conversation. What's up?", markdown=False)
        return
    if cmd == "/status":
        await send(chat_id, await asyncio.to_thread(mac_status), markdown=False)
        return
    if cmd == "/engine":
        items = [e for e in await engines() if e.get("available")]
        mine = user.get("engine") or s["engine"]
        if rest.strip():
            pick = rest.strip().lower()
            chosen = None
            if pick in ("auto", "0"):
                chosen = "auto"
            elif pick.isdigit() and 1 <= int(pick) <= len(items):
                chosen = items[int(pick) - 1]["id"]
            else:
                chosen = next((e["id"] for e in items if pick in (e["id"].lower(), e["name"].lower())), None)
            if not chosen:
                await send(chat_id, "I don't know that engine. Send /engine to see the list.", markdown=False)
                return
            update_user(user["id"], engine=chosen, conversation=None)
            name = "Auto" if chosen == "auto" else next(e["name"] for e in items if e["id"] == chosen)
            await send(chat_id, f"Engine: {name}. New conversation started.", markdown=False)
            return
        lines = [("▶ " if mine == "auto" else "  ") + "0. Auto (best engine for each question)"]
        lines += [("▶ " if e["id"] == mine else "  ") + f"{i}. {e['name']}" for i, e in enumerate(items, 1)]
        await send(chat_id, "Engines (send /engine <number>):\n" + "\n".join(lines), markdown=False)
        return
    if cmd == "/agent":
        if not rest.strip():
            await send(chat_id, "Write the task after /agent, e.g. /agent check my website for broken links", markdown=False)
            return
        task = asyncio.create_task(agent_task(user, chat_id, rest.strip()))
        _tasks.add(task)
        task.add_done_callback(_tasks.discard)
        return
    if cmd:
        await send(chat_id, "Unknown command. " + HELP, markdown=False)
        return

    # pictures
    photo = msg.get("photo")
    doc = msg.get("document") if (msg.get("document") or {}).get("mime_type", "").startswith("image/") else None
    if photo or doc:
        from app.services import images
        try:
            data = await download((photo[-1] if photo else doc)["file_id"])
            pic = await asyncio.to_thread(images.store, (doc or {}).get("file_name") or "telegram-photo.jpg", data)
            text = (text or "What is in this picture?") + "\n\n" + pic["marker"]
        except (TelegramError, images.ImageError) as exc:
            await send(chat_id, f"Could not read the picture: {exc}", markdown=False)
            return
    if msg.get("voice"):
        text = await heard(chat_id, msg["voice"])
        if not text:
            return
    elif msg.get("audio") or msg.get("video_note"):
        await send(chat_id, "I can listen to voice messages, but not to audio files or video messages.", markdown=False)
        return
    if not text:
        return

    # "turn off learning", "wyłącz powiadomienia": a settings change waits for an OK in the app
    from app.services import configurator
    if "<image" not in text and configurator.looks_like_request(text):
        try:
            prop = await configurator.detect(text, "telegram", f"telegram:{user.get('name') or user['id']}")
        except Exception:  # noqa: BLE001
            prop = None
        if prop:
            lines = "\n".join(f"• {c['label']}: {c['show_old']} → {c['show_new']}" for c in prop["changes"])
            await send(chat_id, "I prepared this settings change:\n" + lines +
                       "\n\nFor safety it is applied only after you approve it in the app (Hub).", markdown=False)
            from app.workflows.notify import notify
            notify("Settings change waits for your OK", lines, "info", "configurator", "hub")
            STATE["handled"] += 1
            return

    stop = asyncio.Event()
    typer = asyncio.create_task(typing(chat_id, stop))
    try:
        reply = await answer(user, text, user.get("engine") or s["engine"], s["masking"])
    except HTTPException as exc:
        reply = None
        await send(chat_id, f"⚠️ {exc.detail}", markdown=False)
    except Exception as exc:  # noqa: BLE001
        reply = None
        log.warning("telegram answer failed: %s", exc)
        await send(chat_id, f"⚠️ {str(exc)[:300] or 'Something went wrong'}", markdown=False)
    finally:
        stop.set()
        await typer
    if reply is not None:
        await send(chat_id, reply if reply.strip() else "(The engine gave no answer.)")
    STATE["handled"] += 1


# ---- polling --------------------------------------------------------------------------

async def poll_forever():
    backoff = 2
    while True:
        s = settings()
        tok = token() if s["enabled"] else None
        if not tok:
            STATE["running"] = False
            await asyncio.sleep(5)
            continue
        STATE["running"] = True
        try:
            # long polling: Telegram holds the request up to 25 s until a message arrives
            updates = await call("getUpdates", tok, 40, offset=s["offset"], timeout=25, allowed_updates=["message"])
            STATE.update(last_ok=now(), last_error=None)
            backoff = 2
            if updates:
                change(offset=max(u["update_id"] for u in updates) + 1)
            for u in updates or []:
                task = asyncio.create_task(_safe(u))
                _tasks.add(task)
                task.add_done_callback(_tasks.discard)
        except TelegramError as exc:
            STATE["last_error"] = str(exc)
            if exc.code == 401:
                change(enabled=False)          # token revoked: stop asking
            elif exc.code == 409:
                await _drop_webhook(tok)
            await asyncio.sleep(backoff)
            backoff = min(60, backoff * 2)
        except asyncio.CancelledError:
            STATE["running"] = False
            raise
        except Exception as exc:  # noqa: BLE001
            STATE["last_error"] = f"{type(exc).__name__}: {exc}"[:300]
            await asyncio.sleep(backoff)
            backoff = min(60, backoff * 2)


async def _safe(update):
    try:
        await handle(update)
    except Exception as exc:  # noqa: BLE001
        log.warning("telegram update failed: %s", exc)


async def _drop_webhook(tok):
    try:
        await call("deleteWebhook", tok, drop_pending_updates=False)
    except TelegramError:
        pass


def notify_targets():
    s = settings()
    if not (s["enabled"] and s["notify"] and s["allowed"]):
        return []
    return [u["id"] for u in s["allowed"] if u.get("notify", True)]


def send_notification(title, body, level):
    """Sync (runs in the notifications thread)."""
    icon = {"info": "ℹ️", "warning": "⚠️", "error": "🛑"}.get(level, "ℹ️")
    text = f"{icon} {title}\n{body}".strip()[:MAX_LEN]
    tok = token()
    with httpx.Client(transport=None if transport is None else _SyncBridge(), timeout=20) as c:
        for uid in notify_targets():
            r = c.post(f"{API}/bot{tok}/sendMessage", json={"chat_id": uid, "text": text})
            if r.status_code != 200:
                raise RuntimeError(f"Telegram answered HTTP {r.status_code}")


class _SyncBridge(httpx.BaseTransport):
    """Tests: reuse the async mock transport's handler for the sync client."""
    def handle_request(self, request):
        return transport.handler(request)


# ---- API ----------------------------------------------------------------------------------

def _authorize(request: Request):
    from app.services.model_operations import authorize
    return authorize(request)


router = APIRouter(prefix="/api/v1/telegram", tags=["telegram"], dependencies=[Depends(_authorize)])


def _admin(request: Request):
    if (getattr(request.state, "principal", None) or {}).get("role", "admin") != "admin":
        raise HTTPException(403, "Only an admin can change the Telegram connection")


def view():
    s = settings()
    p = s["pairing"]
    pairing = None
    if p and time.time() < p.get("expires", 0) and s["bot"]:
        pairing = {"link": f"https://t.me/{s['bot']['username']}?start={p['code']}",
                   "code": p["code"], "expires_in": int(p["expires"] - time.time())}
    has_token = bool(token())
    return {"configured": has_token and bool(s["bot"]), "enabled": s["enabled"], "bot": s["bot"],
            "engine": s["engine"], "masking": s["masking"], "notify": s["notify"],
            "allowed": [{k: u.get(k) for k in ("id", "name", "username", "added_at", "engine")} for u in s["allowed"]],
            "requests": s["requests"], "pairing": pairing,
            "state": {**STATE, "running": STATE["running"] and s["enabled"]}}


class TokenBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    token: str = Field(min_length=20, max_length=100)


@router.get("")
async def get_telegram(request: Request):
    _admin(request)
    return view()


@router.put("/token")
async def put_token(body: TokenBody, request: Request):
    _admin(request)
    tok = body.token.strip()
    if not TOKEN_RE.fullmatch(tok):
        raise HTTPException(422, "This does not look like a bot token (123456789:AA…). Get it from @BotFather.")
    try:
        me = await call("getMe", tok)
    except TelegramError as exc:
        raise HTTPException(422, f"Telegram did not accept the token: {exc}")
    await _drop_webhook(tok)
    if TOKEN is None:
        from app.services import vault
        vault.put_secret(SECRET, tok)
        meta = vault.load_meta()
        entry = meta.get(SECRET, {"created_at": vault.now()})
        entry.update(masked=vault.mask(tok), updated_at=vault.now(), description="Telegram bot token")
        meta[SECRET] = entry
        vault.save_meta(meta)
    change(bot={"id": me.get("id"), "username": me.get("username"), "name": me.get("first_name")},
           enabled=True, offset=0, pairing=None)
    audit_log.record("telegram.token", {"bot": me.get("username")})
    return view()


@router.delete("/token")
async def delete_token(request: Request):
    _admin(request)
    if TOKEN is None:
        from app.services import vault
        vault.delete_secret(SECRET)
        meta = vault.load_meta()
        meta.pop(SECRET, None)
        vault.save_meta(meta)
    change(bot=None, enabled=False, pairing=None, offset=0)
    audit_log.record("telegram.removed", {})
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
    if fields.get("enabled") and not token():
        raise HTTPException(409, "Save the bot token first")
    change(**fields)
    audit_log.record("telegram.settings", fields)
    return view()


@router.post("/pair")
async def pair(request: Request):
    _admin(request)
    s = settings()
    if not s["bot"]:
        raise HTTPException(409, "Save the bot token first")
    change(pairing={"code": secrets.token_urlsafe(12).replace("-", "x").replace("_", "y"),
                    "expires": time.time() + PAIR_MINUTES * 60}, enabled=True)
    return view()


class UserBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: int


@router.post("/allow")
async def allow(body: UserBody, request: Request):
    _admin(request)
    s = settings()
    req = next((r for r in s["requests"] if r.get("id") == body.id), None)
    if not req:
        raise HTTPException(404, "No such request")
    if not allowed_user(s, body.id):
        s["allowed"].append({"id": body.id, "name": req.get("name") or str(body.id), "username": req.get("username"),
                             "added_at": now(), "engine": None, "conversation": None})
    s["requests"] = [r for r in s["requests"] if r.get("id") != body.id]
    save_settings(s)
    audit_log.record("telegram.allowed", {"user": body.id})
    try:
        await send(body.id, "✅ You can now talk to Mac Local AI OS here. " + HELP, markdown=False)
    except TelegramError:
        pass
    return view()


@router.delete("/requests/{uid}")
async def dismiss(uid: int, request: Request):
    _admin(request)
    s = settings()
    s["requests"] = [r for r in s["requests"] if r.get("id") != uid]
    save_settings(s)
    return view()


@router.delete("/allowed/{uid}")
async def remove_user(uid: int, request: Request):
    _admin(request)
    s = settings()
    s["allowed"] = [u for u in s["allowed"] if u["id"] != uid]
    save_settings(s)
    audit_log.record("telegram.removed_user", {"user": uid})
    return view()


@router.post("/test")
async def test(request: Request):
    _admin(request)
    s = settings()
    if not s["allowed"]:
        raise HTTPException(409, "Nobody is allowed yet: add yourself with the pairing link first")
    sent = 0
    for u in s["allowed"]:
        try:
            await send(u["id"], "👋 Hello from Mac Local AI OS. Everything works.", markdown=False)
            sent += 1
        except TelegramError as exc:
            raise HTTPException(502, f"Telegram: {exc}")
    return {"sent": sent}
