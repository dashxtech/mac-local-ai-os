"""Discord: talk to Mac Local AI OS in direct messages with your own bot.

You create an application in the Discord Developer Portal, add a bot and
paste its token here (it is kept in the API Vault / Keychain as
"discord-bot"). The app keeps one outgoing connection to Discord's gateway
(a websocket), so no port is opened and nothing needs to be reachable from
the internet.

The bot only answers direct messages, and only people on the allowlist.
You add yourself by sending the bot "pair <code>" (the code is shown in the
app and valid 10 minutes); anybody else gets a polite "this bot is private"
plus their Discord ID and shows up under "Asked for access" in the app.

What allowed people can do (same as Telegram):
* chat with the engine picked here (Auto by default); chats are saved as
  conversations "Discord: ..." and go through the same rules as the app
  (secret masking for cloud engines, live web answers, pictures);
* !agent <task> gives a task to the Supervisor and reports back when done;
  approvals still happen only in the app;
* !status, !new, !engine, !help;
* the app's notifications can go there.
"""
import asyncio
import json
import logging
import os
import random
import re
import secrets
import time

import httpx
from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field

from app.core.config import DATA_DIR
from app.services import audit_log
from app.services import telegram as tg

log = logging.getLogger(__name__)
API = "https://discord.com/api/v10"
SETTINGS_FILE = DATA_DIR / "discord.json"
SECRET = "discord-bot"
TOKEN_RE = re.compile(r"^[A-Za-z0-9_-]{20,40}\.[A-Za-z0-9_-]{4,10}\.[A-Za-z0-9_-]{20,60}$")
MAX_LEN = 1900                 # Discord allows 2000 characters per message
PAIR_MINUTES = 10
MAX_PICTURE = 20 * 1024 * 1024
INTENTS = 1 << 12              # DIRECT_MESSAGES only; message text in DMs needs no privileged intent
ID_RE = re.compile(r"^\d{5,25}$")
transport = None               # tests inject an httpx.MockTransport
TOKEN = None                   # tests: a fake token instead of the Keychain
connect = None                 # tests: a fake websocket connect(url)
DC_PROMPT = ("You are answering in Discord direct messages. Keep answers short and clear. "
             "Markdown (bold, lists, code blocks) is fine; avoid tables and long code unless asked.")
HELP = ("Mac Local AI OS on Discord\n\n"
        "Just write: I answer with the engine set for you (Auto picks the best one).\n"
        "!agent <task> - give a task to the Supervisor, I report back here\n"
        "!engine - show or change the engine (!engine 2)\n"
        "!new - start a new conversation\n"
        "!status - how the Mac is doing\n"
        "Pictures work too (with an engine that can see them). Approvals happen only in the app.")

STATE = {"running": False, "connected": False, "last_ok": None, "last_error": None, "handled": 0}
_user_locks = {}
_refused_at = {}
_tasks = set()


class DiscordError(Exception):
    def __init__(self, message, code=None):
        super().__init__(message)
        self.code = code


class Fatal(Exception):
    """Discord refused the token or the intents: stop until the user fixes it."""


# ---- settings --------------------------------------------------------------------

def settings():
    try:
        raw = json.loads(SETTINGS_FILE.read_text())
        raw = raw if isinstance(raw, dict) else {}
    except (OSError, ValueError):
        raw = {}
    allowed = [u for u in raw.get("allowed") or [] if isinstance(u, dict) and ID_RE.match(str(u.get("id") or ""))]
    return {
        "enabled": raw.get("enabled") is True,
        "bot": raw.get("bot") if isinstance(raw.get("bot"), dict) else None,
        "engine": str(raw.get("engine") or "auto")[:60],
        "masking": raw.get("masking") if raw.get("masking") in ("default", "off", "full") else "default",
        "notify": raw.get("notify", True) is not False,
        "allowed": allowed,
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


def allowed_user(s, uid):
    return next((u for u in s["allowed"] if u["id"] == uid), None)


def update_user(uid, **fields):
    s = settings()
    for u in s["allowed"]:
        if u["id"] == uid:
            u.update(fields)
    save_settings(s)


def display_name(author):
    return str(author.get("global_name") or author.get("username") or author.get("id"))[:60]


# ---- REST API ----------------------------------------------------------------------

def _client(timeout=30):
    return httpx.AsyncClient(transport=transport, timeout=httpx.Timeout(timeout, connect=10))


def _headers(tok):
    return {"Authorization": f"Bot {tok}", "User-Agent": "DiscordBot (https://dashxtech.com, 1.0) MacLocalAIOS"}


async def call(method, path, tok=None, body=None, http_timeout=30):
    tok = tok or token()
    if not tok:
        raise DiscordError("No bot token saved")
    for _ in range(3):
        try:
            async with _client(http_timeout) as c:
                r = await c.request(method, API + path, headers=_headers(tok), json=body)
        except httpx.HTTPError as exc:
            raise DiscordError(f"Discord is not reachable ({type(exc).__name__})")
        if r.status_code == 429:                       # rate limited: wait as told, then retry
            try:
                wait = float(r.json().get("retry_after") or 1)
            except ValueError:
                wait = 1
            await asyncio.sleep(min(wait, 10))
            continue
        if r.status_code == 204:
            return None
        try:
            data = r.json()
        except ValueError:
            data = None
        if r.status_code >= 400:
            msg = (data or {}).get("message") if isinstance(data, dict) else None
            raise DiscordError(str(msg or f"Discord answered HTTP {r.status_code}")[:300], r.status_code)
        return data
    raise DiscordError("Discord keeps asking to slow down", 429)


async def send(channel_id, text):
    for piece in tg.chunks(text, MAX_LEN):
        await call("POST", f"/channels/{channel_id}/messages",
                   body={"content": piece, "allowed_mentions": {"parse": []}, "flags": 4})   # 4 = no link previews


async def typing(channel_id, stop):
    while not stop.is_set():
        try:
            await call("POST", f"/channels/{channel_id}/typing", http_timeout=10)
        except DiscordError:
            pass
        try:
            await asyncio.wait_for(stop.wait(), 8)       # Discord shows "typing" for 10 s
        except asyncio.TimeoutError:
            pass


async def dm_channel(uid):
    s = settings()
    u = allowed_user(s, uid)
    if u and u.get("channel"):
        return u["channel"]
    ch = await call("POST", "/users/@me/channels", body={"recipient_id": uid})
    if u:
        update_user(uid, channel=ch["id"])
    return ch["id"]


async def download(attachment):
    if (attachment.get("size") or 0) > MAX_PICTURE:
        raise DiscordError("The file is too large (max 20 MB)")
    url = str(attachment.get("url") or "")
    if not re.match(r"^https://(cdn|media)\.discordapp\.(com|net)/", url):
        raise DiscordError("Unexpected attachment address")
    async with _client(60) as c:
        r = await c.get(url)
    if r.status_code != 200 or len(r.content) > MAX_PICTURE:
        raise DiscordError("Could not download the picture from Discord")
    return r.content


# ---- incoming messages ----------------------------------------------------------------

async def handle(msg):
    """One MESSAGE_CREATE from the gateway."""
    if not isinstance(msg, dict) or msg.get("guild_id"):
        return                                        # servers are ignored: DMs only
    author = msg.get("author") or {}
    uid = str(author.get("id") or "")
    s = settings()
    if not ID_RE.match(uid) or author.get("bot") or (s["bot"] and uid == str(s["bot"].get("id"))):
        return
    channel_id = msg.get("channel_id")
    text = (msg.get("content") or "").strip()

    low = text.lower()
    if low.startswith("pair ") or low.startswith("!pair "):
        code = text.split(maxsplit=1)[1].strip()
        p = s["pairing"]
        if p and secrets.compare_digest(code, str(p.get("code"))) and time.time() < p.get("expires", 0):
            if not allowed_user(s, uid):
                s["allowed"].append({"id": uid, "name": display_name(author), "username": author.get("username"),
                                     "added_at": tg.now(), "engine": None, "conversation": None, "channel": channel_id})
            s["pairing"] = None
            s["requests"] = [r for r in s["requests"] if r.get("id") != uid]
            save_settings(s)
            audit_log.record("discord.paired", {"user": uid, "name": display_name(author)})
            await send(channel_id, "✅ Connected to Mac Local AI OS. " + HELP)
            return

    user = allowed_user(s, uid)
    if not user:
        if not any(r.get("id") == uid for r in s["requests"]):
            s["requests"].append({"id": uid, "name": display_name(author), "username": author.get("username"),
                                  "at": tg.now(), "text": text[:120]})
            save_settings(s)
            audit_log.record("discord.refused", {"user": uid, "name": display_name(author)})
        if time.time() - _refused_at.get(uid, 0) > 600:
            _refused_at[uid] = time.time()
            await send(channel_id, "🔒 This bot is private. Ask its owner to allow you in Mac Local AI OS "
                       f"(App Integrations › Discord). Your Discord ID: {uid}")
        return
    if user.get("channel") != channel_id:
        update_user(uid, channel=channel_id)

    lock = _user_locks.setdefault(uid, asyncio.Lock())
    async with lock:
        await serve(user, s, channel_id, msg, text)


async def serve(user, s, channel_id, msg, text):
    cmd, _, rest = text.partition(" ") if text.startswith(("!", "/")) else ("", "", "")
    cmd = cmd[1:].lower()
    if cmd in ("help", "start"):
        await send(channel_id, HELP)
        return
    if cmd == "new":
        update_user(user["id"], conversation=None)
        await send(channel_id, "🆕 New conversation. What's up?")
        return
    if cmd == "status":
        await send(channel_id, await asyncio.to_thread(tg.mac_status))
        return
    if cmd == "engine":
        items = [e for e in await tg.engines() if e.get("available")]
        mine = user.get("engine") or s["engine"]
        if rest.strip():
            pick = rest.strip().lower()
            if pick in ("auto", "0"):
                chosen = "auto"
            elif pick.isdigit() and 1 <= int(pick) <= len(items):
                chosen = items[int(pick) - 1]["id"]
            else:
                chosen = next((e["id"] for e in items if pick in (e["id"].lower(), e["name"].lower())), None)
            if not chosen:
                await send(channel_id, "I don't know that engine. Send !engine to see the list.")
                return
            update_user(user["id"], engine=chosen, conversation=None)
            name = "Auto" if chosen == "auto" else next(e["name"] for e in items if e["id"] == chosen)
            await send(channel_id, f"Engine: {name}. New conversation started.")
            return
        lines = [("▶ " if mine == "auto" else "  ") + "0. Auto (best engine for each question)"]
        lines += [("▶ " if e["id"] == mine else "  ") + f"{i}. {e['name']}" for i, e in enumerate(items, 1)]
        await send(channel_id, "Engines (send !engine <number>):\n" + "\n".join(lines))
        return
    if cmd == "agent":
        if not rest.strip():
            await send(channel_id, "Write the task after !agent, e.g. !agent check my website for broken links")
            return
        task = asyncio.create_task(agent_task(user, channel_id, rest.strip()))
        _tasks.add(task)
        task.add_done_callback(_tasks.discard)
        return
    if cmd and text.startswith("!"):
        await send(channel_id, "Unknown command. " + HELP)
        return

    # pictures
    pics = [a for a in msg.get("attachments") or [] if str(a.get("content_type") or "").startswith("image/")]
    if pics:
        from app.services import images
        try:
            data = await download(pics[0])
            pic = await asyncio.to_thread(images.store, pics[0].get("filename") or "discord-picture.png", data)
            text = (text or "What is in this picture?") + "\n\n" + pic["marker"]
        except (DiscordError, images.ImageError) as exc:
            await send(channel_id, f"Could not read the picture: {exc}")
            return
    elif msg.get("attachments") and not text:
        await send(channel_id, "Only pictures are supported as attachments. Please type your question.")
        return
    if not text:
        return

    # "turn off learning": a settings change waits for an OK in the app
    from app.services import configurator
    if "<image" not in text and configurator.looks_like_request(text):
        try:
            prop = await configurator.detect(text, "discord", f"discord:{user.get('name') or user['id']}")
        except Exception:  # noqa: BLE001
            prop = None
        if prop:
            lines = "\n".join(f"• {c['label']}: {c['show_old']} → {c['show_new']}" for c in prop["changes"])
            await send(channel_id, "I prepared this settings change:\n" + lines +
                       "\n\nFor safety it is applied only after you approve it in the app (Hub).")
            from app.workflows.notify import notify
            notify("Settings change waits for your OK", lines, "info", "configurator", "hub")
            STATE["handled"] += 1
            return

    stop = asyncio.Event()
    typer = asyncio.create_task(typing(channel_id, stop))
    try:
        reply = await answer(user, text, user.get("engine") or s["engine"], s["masking"])
    except HTTPException as exc:
        reply = None
        await send(channel_id, f"⚠️ {exc.detail}")
    except Exception as exc:  # noqa: BLE001
        reply = None
        log.warning("discord answer failed: %s", exc)
        await send(channel_id, f"⚠️ {str(exc)[:300] or 'Something went wrong'}")
    finally:
        stop.set()
        await typer
    if reply is not None:
        await send(channel_id, reply if reply.strip() else "(The engine gave no answer.)")
    STATE["handled"] += 1


async def answer(user, text, engine, masking):
    return await tg.answer(user, text, engine, masking, channel="Discord", prompt=DC_PROMPT,
                           remember=lambda conv: update_user(user["id"], conversation=conv))


async def agent_task(user, channel_id, text):
    from app.agents import store, tools
    from app.agents.runtime import events, runtime
    agent = store.get_agent("supervisor")
    if not agent or not agent.get("enabled"):
        await send(channel_id, "The Supervisor agent is switched off in the app.")
        return
    t = store.create_task("supervisor", text, workspace=str(tools.default_workspace("supervisor")),
                          created_by=f"discord:{user['name']}")
    audit_log.record("agent.task", {"task": t["id"], "agent": "supervisor", "by": f"discord:{user['name']}"})
    events.publish("task", task_id=t["id"], agent_id="supervisor", status="queued", title=t["title"], parent_id=None)
    runtime.notify()
    await send(channel_id, f"🧭 The Supervisor got the task “{t['title']}”. I will write here when it is done.")
    told_wait = False
    deadline = time.monotonic() + 3 * 3600
    while time.monotonic() < deadline:
        await asyncio.sleep(5)
        cur = store.get_task(t["id"]) or {}
        status = cur.get("status")
        if status == "waiting_approval" and not told_wait:
            told_wait = True
            await send(channel_id, "⏳ The task waits for your OK in Approvals in the app." + tg.link("Approvals"))
        if status in ("completed", "failed", "cancelled"):
            if status == "completed":
                await send(channel_id, "✅ " + (cur.get("result") or "Done."))
            else:
                await send(channel_id, f"⚠️ The task {status}: {cur.get('error') or ''}".strip())
            return
    await send(channel_id, "The task is still running; see Activity & Runs in the app.")


# ---- gateway (websocket) ------------------------------------------------------------------

FATAL_CLOSE = {4004: "Discord did not accept the bot token", 4010: "Invalid shard", 4011: "Sharding required",
               4012: "Invalid API version", 4013: "Invalid intents", 4014: "Discord refused the intents"}


def _connect(url):
    if connect is not None:
        return connect(url)
    from websockets.asyncio.client import connect as ws_connect
    return ws_connect(url, max_size=2 ** 22, open_timeout=20, close_timeout=5)


async def session(tok, resume=None):
    """Run one gateway connection until it drops. Returns resume info for the next one."""
    if resume and resume.get("url"):
        url = resume["url"]
    else:
        info = await call("GET", "/gateway/bot", tok)
        url = info["url"]
    url = url.rstrip("/") + "/?v=10&encoding=json"
    seq = {"n": resume.get("seq") if resume else None}
    out = dict(resume or {})
    acked = {"ok": True}

    async with _connect(url) as ws:
        hello = json.loads(await asyncio.wait_for(ws.recv(), 30))
        if hello.get("op") != 10:
            raise DiscordError("Unexpected first message from Discord")
        interval = hello["d"]["heartbeat_interval"] / 1000

        async def beat():
            await asyncio.sleep(interval * random.random())
            while True:
                if not acked["ok"]:                   # zombie connection: reconnect
                    await ws.close(4000)
                    return
                acked["ok"] = False
                await ws.send(json.dumps({"op": 1, "d": seq["n"]}))
                await asyncio.sleep(interval)

        if resume and resume.get("session_id"):
            await ws.send(json.dumps({"op": 6, "d": {"token": tok, "session_id": resume["session_id"],
                                                     "seq": resume.get("seq")}}))
        else:
            await ws.send(json.dumps({"op": 2, "d": {
                "token": tok, "intents": INTENTS,
                "properties": {"os": "macos", "browser": "mac-local-ai-os", "device": "mac-local-ai-os"}}}))
        heart = asyncio.create_task(beat())
        try:
            try:
                async for raw in ws:
                    ev = json.loads(raw)
                    op = ev.get("op")
                    if ev.get("s") is not None:
                        seq["n"] = ev["s"]
                        out["seq"] = ev["s"]
                    if op == 11:
                        acked["ok"] = True
                    elif op == 1:
                        await ws.send(json.dumps({"op": 1, "d": seq["n"]}))
                    elif op == 7:                         # Discord asks us to reconnect and resume
                        return out
                    elif op == 9:                         # invalid session: identify again
                        await asyncio.sleep(1 + 4 * random.random())
                        return {} if not ev.get("d") else out
                    elif op == 0:
                        t, d = ev.get("t"), ev.get("d") or {}
                        STATE.update(connected=True, last_ok=tg.now(), last_error=None)
                        if t == "READY":
                            out.update(session_id=d.get("session_id"), url=d.get("resume_gateway_url"))
                        elif t == "MESSAGE_CREATE":
                            task = asyncio.create_task(_safe(d))
                            _tasks.add(task)
                            task.add_done_callback(_tasks.discard)
            except Exception as exc:  # noqa: BLE001 - a closed socket ends the session
                if not type(exc).__name__.startswith("ConnectionClosed"):
                    raise
        finally:
            heart.cancel()
            STATE["connected"] = False
    code = getattr(ws, "close_code", None)
    if code in FATAL_CLOSE:
        raise Fatal(FATAL_CLOSE[code])
    if code in (4007, 4009):                          # bad sequence / session timed out
        return {}
    return out


async def run_forever():
    backoff = 2
    resume = {}
    while True:
        s = settings()
        tok = token() if s["enabled"] else None
        if not tok:
            STATE.update(running=False, connected=False)
            resume = {}
            await asyncio.sleep(5)
            continue
        STATE["running"] = True
        started = time.monotonic()
        try:
            resume = await session(tok, resume)
            if time.monotonic() - started > 60:
                backoff = 2
            await asyncio.sleep(1)
        except Fatal as exc:
            STATE.update(last_error=str(exc), connected=False)
            change(enabled=False)
            resume = {}
        except DiscordError as exc:
            STATE["last_error"] = str(exc)
            if exc.code == 401:
                change(enabled=False)
            resume = {}
            await asyncio.sleep(backoff)
            backoff = min(60, backoff * 2)
        except asyncio.CancelledError:
            STATE.update(running=False, connected=False)
            raise
        except Exception as exc:  # noqa: BLE001 - network drops, closed sockets
            STATE["last_error"] = f"{type(exc).__name__}: {exc}"[:300]
            await asyncio.sleep(backoff)
            backoff = min(60, backoff * 2)


async def _safe(msg):
    try:
        await handle(msg)
    except Exception as exc:  # noqa: BLE001
        log.warning("discord message failed: %s", exc)


# ---- notifications ------------------------------------------------------------------------

def notify_targets():
    s = settings()
    if not (s["enabled"] and s["notify"] and s["allowed"]):
        return []
    return [u for u in s["allowed"] if u.get("notify", True)]


def send_notification(title, body, level):
    """Sync (runs in the notifications thread)."""
    icon = {"info": "ℹ️", "warning": "⚠️", "error": "🛑"}.get(level, "ℹ️")
    text = f"{icon} **{title}**\n{body}".strip()[:MAX_LEN]
    tok = token()
    with httpx.Client(transport=None if transport is None else _SyncBridge(), timeout=20) as c:
        for u in notify_targets():
            ch = u.get("channel")
            if not ch:
                r = c.post(f"{API}/users/@me/channels", headers=_headers(tok), json={"recipient_id": u["id"]})
                if r.status_code != 200:
                    raise RuntimeError(f"Discord answered HTTP {r.status_code}")
                ch = r.json()["id"]
                update_user(u["id"], channel=ch)
            r = c.post(f"{API}/channels/{ch}/messages", headers=_headers(tok),
                       json={"content": text, "allowed_mentions": {"parse": []}, "flags": 4})
            if r.status_code not in (200, 201):
                raise RuntimeError(f"Discord answered HTTP {r.status_code}")


class _SyncBridge(httpx.BaseTransport):
    def handle_request(self, request):
        return transport.handler(request)


# ---- API ----------------------------------------------------------------------------------

def _authorize(request: Request):
    from app.services.model_operations import authorize
    return authorize(request)


router = APIRouter(prefix="/api/v1/discord", tags=["discord"], dependencies=[Depends(_authorize)])


def _admin(request: Request):
    if (getattr(request.state, "principal", None) or {}).get("role", "admin") != "admin":
        raise HTTPException(403, "Only an admin can change the Discord connection")


def view():
    s = settings()
    p = s["pairing"]
    pairing = None
    if p and time.time() < p.get("expires", 0) and s["bot"]:
        pairing = {"code": p["code"], "message": f"pair {p['code']}", "expires_in": int(p["expires"] - time.time())}
    bot = s["bot"]
    links = None
    if bot and bot.get("id"):
        # a DM needs a way to reach the bot: add it to your account (user install) or to one of your servers
        links = {"profile": f"https://discord.com/users/{bot['id']}",
                 "add_to_server": f"https://discord.com/oauth2/authorize?client_id={bot['id']}&scope=bot&permissions=0"}
    return {"configured": bool(token()) and bool(bot), "enabled": s["enabled"], "bot": bot, "links": links,
            "engine": s["engine"], "masking": s["masking"], "notify": s["notify"],
            "allowed": [{k: u.get(k) for k in ("id", "name", "username", "added_at", "engine")} for u in s["allowed"]],
            "requests": s["requests"], "pairing": pairing,
            "state": {**STATE, "running": STATE["running"] and s["enabled"],
                      "connected": STATE["connected"] and s["enabled"]}}


class TokenBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    token: str = Field(min_length=50, max_length=120)


@router.get("")
async def get_discord(request: Request):
    _admin(request)
    return view()


@router.put("/token")
async def put_token(body: TokenBody, request: Request):
    _admin(request)
    tok = body.token.strip()
    if tok.lower().startswith("bot "):
        tok = tok[4:].strip()
    if not TOKEN_RE.fullmatch(tok):
        raise HTTPException(422, "This does not look like a bot token. Copy it from Developer Portal › your app › Bot › Reset Token.")
    try:
        me = await call("GET", "/users/@me", tok)
    except DiscordError as exc:
        raise HTTPException(422, f"Discord did not accept the token: {exc}")
    if not me.get("bot"):
        raise HTTPException(422, "This token does not belong to a bot")
    if TOKEN is None:
        from app.services import vault
        vault.put_secret(SECRET, tok)
        meta = vault.load_meta()
        entry = meta.get(SECRET, {"created_at": vault.now()})
        entry.update(masked=vault.mask(tok), updated_at=vault.now(), description="Discord bot token")
        meta[SECRET] = entry
        vault.save_meta(meta)
    change(bot={"id": str(me.get("id")), "username": me.get("username"), "name": me.get("global_name") or me.get("username")},
           enabled=True, pairing=None)
    audit_log.record("discord.token", {"bot": me.get("username")})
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
    change(bot=None, enabled=False, pairing=None)
    audit_log.record("discord.removed", {})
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
    audit_log.record("discord.settings", fields)
    return view()


@router.post("/pair")
async def pair(request: Request):
    _admin(request)
    s = settings()
    if not s["bot"]:
        raise HTTPException(409, "Save the bot token first")
    change(pairing={"code": f"{secrets.randbelow(10**8):08d}", "expires": time.time() + PAIR_MINUTES * 60}, enabled=True)
    return view()


class UserBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: str = Field(pattern=r"^\d{5,25}$")


@router.post("/allow")
async def allow(body: UserBody, request: Request):
    _admin(request)
    s = settings()
    req = next((r for r in s["requests"] if r.get("id") == body.id), None)
    if not req:
        raise HTTPException(404, "No such request")
    if not allowed_user(s, body.id):
        s["allowed"].append({"id": body.id, "name": req.get("name") or body.id, "username": req.get("username"),
                             "added_at": tg.now(), "engine": None, "conversation": None, "channel": None})
    s["requests"] = [r for r in s["requests"] if r.get("id") != body.id]
    save_settings(s)
    audit_log.record("discord.allowed", {"user": body.id})
    try:
        await send(await dm_channel(body.id), "✅ You can now talk to Mac Local AI OS here. " + HELP)
    except DiscordError:
        pass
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
    audit_log.record("discord.removed_user", {"user": uid})
    return view()


@router.post("/test")
async def test(request: Request):
    _admin(request)
    s = settings()
    if not s["allowed"]:
        raise HTTPException(409, "Nobody is connected yet")
    sent = 0
    for u in s["allowed"]:
        try:
            await send(await dm_channel(u["id"]), "👋 Test message from Mac Local AI OS.")
            sent += 1
        except DiscordError as exc:
            raise HTTPException(502, f"Discord: {exc}")
    return {"sent": sent}
