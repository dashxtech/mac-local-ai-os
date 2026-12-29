"""167K: notifications: the in-app list, optional macOS banner, and optional
copies to your own Slack channel or your own email address.

Slack uses a Slack app you connected on the App Integrations page (its
incoming webhook). Email uses your SMTP server; the password lives in the
API Vault as "notify-smtp". These channels only carry the app's own
notifications to you (alerts, approvals, workflow results): they are never
available to agents, which still only write drafts.
"""
import json
import logging
import os
import shutil
import smtplib
import ssl
import subprocess
import threading
from email.message import EmailMessage

import httpx
from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, ConfigDict, Field

from app.core.config import DATA_DIR
from app.workflows import store

log = logging.getLogger(__name__)
SETTINGS_FILE = DATA_DIR / "notification-settings.json"
SMTP_SECRET = "notify-smtp"
LEVELS = {"info": 0, "warning": 1, "error": 2}
_status = {"slack": None, "email": None, "telegram": None, "discord": None, "imessage": None, "whatsapp": None}   # last send result per channel


def _email_defaults():
    return {"enabled": False, "host": "", "port": 587, "security": "starttls", "user": "",
            "sender": "", "to": ""}


def settings():
    try:
        s = json.loads(SETTINGS_FILE.read_text())
    except (OSError, ValueError):
        s = {}
    email = {**_email_defaults(), **(s.get("email") if isinstance(s.get("email"), dict) else {})}
    return {"macos": bool(s.get("macos", True)), "approvals": bool(s.get("approvals", True)),
            "slack_app": str(s.get("slack_app") or ""),
            "min_level": s.get("min_level") if s.get("min_level") in LEVELS else "warning",
            "email": email}


def save_settings(s):
    SETTINGS_FILE.parent.mkdir(parents=True, exist_ok=True)
    tmp = SETTINGS_FILE.with_suffix(".tmp")
    tmp.write_text(json.dumps(s, indent=1))
    os.replace(tmp, SETTINGS_FILE)


def macos_banner(title, body):
    osa = shutil.which("osascript")
    if not osa:
        return
    script = ('on run argv\ndisplay notification (item 2 of argv) with title "Mac Local AI OS" '
              'subtitle (item 1 of argv)\nend run')
    try:
        subprocess.Popen([osa, "-e", script, title[:120], body[:400]],
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except OSError:
        pass


# ---- external channels ------------------------------------------------------------

ICON = {"info": "ℹ️", "warning": "⚠️", "error": "🛑"}


def send_slack(s, title, body, level):
    from app.integrations import apps
    app = apps.get(s["slack_app"])
    if not app or app["type"] != "slack":
        raise RuntimeError("The Slack app for notifications is no longer connected")
    url = apps.secret_for(app)
    apps.check_https(url, ["hooks.slack.com"])
    text = f"{ICON.get(level, '')} *{title}*" + (f"\n{body[:2500]}" if body else "")
    r = httpx.post(url, json={"text": text}, timeout=15)
    if r.status_code >= 300:
        raise RuntimeError(f"Slack answered HTTP {r.status_code}")


def send_email(s, title, body, level):
    e = s["email"]
    if not (e["host"] and e["to"]):
        raise RuntimeError("Email server and address are not set")
    from app.services import vault
    password = vault.get_secret(SMTP_SECRET) if e["user"] else None
    msg = EmailMessage()
    msg["Subject"] = f"[Mac Local AI OS] {title}"[:200]
    msg["From"] = e["sender"] or e["user"] or e["to"]
    msg["To"] = e["to"]
    msg.set_content((body or title) + "\n\n-- Mac Local AI OS notification (" + level + ")")
    ctx = ssl.create_default_context()
    port = int(e["port"] or (465 if e["security"] == "ssl" else 587))
    if e["security"] == "ssl":
        server = smtplib.SMTP_SSL(e["host"], port, timeout=20, context=ctx)
    else:
        server = smtplib.SMTP(e["host"], port, timeout=20)
    with server:
        if e["security"] == "starttls":
            server.starttls(context=ctx)
        if e["user"]:
            if not password:
                raise RuntimeError("The SMTP password is missing; save it again")
            server.login(e["user"], password)
        server.send_message(msg)


def send_telegram(s, title, body, level):
    from app.services import telegram
    telegram.send_notification(title, body, level)


def send_discord(s, title, body, level):
    from app.services import discord
    discord.send_notification(title, body, level)


def send_imessage(s, title, body, level):
    from app.services import imessage
    imessage.send_notification(title, body, level)


def send_whatsapp(s, title, body, level):
    from app.services import whatsapp
    whatsapp.send_notification(title, body, level)


SENDERS = {"slack": send_slack, "email": send_email, "telegram": send_telegram, "discord": send_discord,
           "imessage": send_imessage, "whatsapp": send_whatsapp}


def _deliver(channel, s, title, body, level):
    try:
        SENDERS[channel](s, title, body, level)
        _status[channel] = {"ok": True, "at": store.now(), "error": None}
    except Exception as exc:  # noqa: BLE001 - a failing channel must never break the app
        _status[channel] = {"ok": False, "at": store.now(), "error": str(exc)[:300]}
        log.warning("notification via %s failed: %s", channel, exc)


def _spawn(fn, *args):
    threading.Thread(target=fn, args=args, daemon=True).start()


def channels(s, level):
    if LEVELS.get(level, 0) < LEVELS[s["min_level"]]:
        return []
    out = []
    if s["slack_app"]:
        out.append("slack")
    if s["email"]["enabled"]:
        out.append("email")
    try:
        from app.services import telegram
        if telegram.notify_targets():
            out.append("telegram")
    except Exception:  # noqa: BLE001
        pass
    try:
        from app.services import discord
        if discord.notify_targets():
            out.append("discord")
    except Exception:  # noqa: BLE001
        pass
    for name in ("imessage", "whatsapp"):
        try:
            import importlib
            if importlib.import_module(f"app.services.{name}").notify_targets():
                out.append(name)
        except Exception:  # noqa: BLE001
            pass
    return out


def notify(title, body="", level="info", source="system", link=None):
    store.insert("notifications", {"id": store.new_id(), "level": level, "title": title[:200],
                                   "body": body[:4000], "source": source, "link": link,
                                   "read": 0, "created_at": store.now()})
    s = settings()
    if s["macos"]:
        macos_banner(title, body)
    for ch in channels(s, level):
        _spawn(_deliver, ch, s, title, body, level)
    try:
        from app.services import automations
        automations.on_notification(title, body, level, source)
    except Exception:  # noqa: BLE001
        pass
    try:
        from app.agents.runtime import events
        events.publish("notification", title=title, level=level)
    except Exception:  # noqa: BLE001
        pass


APPROVAL_DAYS = 7     # an agent approval nobody answered expires (the step is skipped)
KEEP_DAYS = 30        # read notifications older than this are removed


def _days_ago(days):
    from datetime import datetime, timedelta, timezone
    return (datetime.now(timezone.utc) - timedelta(days=days)).isoformat()


def _approval_open(link):
    """True while the approval a notification points to still waits for an answer."""
    link = link or ""
    if link.startswith("approval:"):
        from app.agents import store as astore
        a = astore.get_approval(link.split(":", 1)[1])
        return bool(a and a["status"] == "pending")
    if link.startswith("wf-approval:"):
        a = store.q1("SELECT status FROM approvals WHERE id=?", (link.split(":", 1)[1],))
        return bool(a and a["status"] == "pending")
    return None


def _handled(n):
    """An approval notification whose request was answered, expired or is gone."""
    link = n.get("link") or ""
    if link.startswith(("approval:", "wf-approval:")):
        return not _approval_open(link)
    if link == "approvals":  # older notifications without the approval id
        if n.get("source") == "agent":
            from app.agents import store as astore
            return not astore.list_approvals("pending", limit=1)
        if n.get("source") == "workflow":
            return not store.q1("SELECT id FROM approvals WHERE status='pending' LIMIT 1")
    return False


def tidy():
    """Expire agent approvals nobody answered for a week, mark notifications about
    answered approvals as read and drop old read notifications."""
    from app.agents import store as astore
    from app.agents.runtime import runtime
    cutoff = _days_ago(APPROVAL_DAYS)
    for a in astore.list_approvals("pending", limit=500):
        if a["created_at"] < cutoff:
            runtime.decide(a["id"], False, "system",
                           note=f"Expired: nobody answered in {APPROVAL_DAYS} days")
    for n in store.q("SELECT * FROM notifications WHERE read=0 AND link IS NOT NULL AND link != ''"):
        if _handled(n):
            store.ex("UPDATE notifications SET read=1 WHERE id=?", (n["id"],))
    store.ex("DELETE FROM notifications WHERE read=1 AND created_at < ?", (_days_ago(KEEP_DAYS),))


def _authorize(request):
    from app.services.model_operations import authorize
    return authorize(request)


def make_router():
    from fastapi import Request

    def auth(request: Request):
        return _authorize(request)

    router = APIRouter(prefix="/api/v1/notifications", tags=["notifications"],
                       dependencies=[Depends(auth)])

    def admin(request):
        if (getattr(request.state, "principal", None) or {}).get("role", "admin") != "admin":
            raise HTTPException(403, "Only an admin can change where notifications go")

    def view():
        from app.services import vault
        s = settings()
        s["email"] = {**s["email"], "has_password": bool(vault.load_meta().get(SMTP_SECRET))}
        s["status"] = dict(_status)
        return s

    @router.get("")
    async def list_notifications(unread: bool = False, limit: int = Query(default=100, le=500)):
        try:
            tidy()
        except Exception:  # noqa: BLE001 - tidying must never hide the list
            log.exception("notification tidy failed")
        sql = "SELECT * FROM notifications" + (" WHERE read=0" if unread else "") + \
              " ORDER BY created_at DESC LIMIT ?"
        items = store.q(sql, (limit,))
        for n in items:
            n["resolved"] = _handled(n)
        count = store.q1("SELECT COUNT(*) AS n FROM notifications WHERE read=0")["n"]
        return {"notifications": items, "unread": count, "settings": view()}

    @router.post("/read")
    async def mark_read():
        store.ex("UPDATE notifications SET read=1 WHERE read=0")
        return {"ok": True}

    class Email(BaseModel):
        model_config = ConfigDict(extra="forbid")
        enabled: bool = False
        host: str = Field(default="", max_length=200)
        port: int = Field(default=587, ge=1, le=65535)
        security: str = Field(default="starttls", pattern="^(starttls|ssl|none)$")
        user: str = Field(default="", max_length=200)
        sender: str = Field(default="", max_length=200)
        to: str = Field(default="", max_length=200)
        password: str | None = Field(default=None, max_length=500)

    class Settings(BaseModel):
        model_config = ConfigDict(extra="forbid")
        macos: bool = True
        approvals: bool = True
        slack_app: str | None = None
        min_level: str | None = Field(default=None, pattern="^(info|warning|error)$")
        email: Email | None = None

    @router.put("/settings")
    async def put_settings(body: Settings, request: Request):
        cur = settings()
        new = {**cur, "macos": body.macos, "approvals": body.approvals}
        external = body.slack_app is not None or body.email is not None or body.min_level is not None
        if external:
            admin(request)
        if body.min_level:
            new["min_level"] = body.min_level
        if body.slack_app is not None:
            if body.slack_app:
                from app.integrations import apps
                a = apps.get(body.slack_app)
                if not a or a["type"] != "slack":
                    raise HTTPException(422, "Pick a connected Slack app")
            new["slack_app"] = body.slack_app
        if body.email is not None:
            e = body.email.model_dump()
            pw = e.pop("password")
            if e["enabled"]:
                if not e["host"] or "@" not in e["to"]:
                    raise HTTPException(422, "Enter the mail server and your email address")
                if e["security"] == "none" and e["user"]:
                    raise HTTPException(422, "Use STARTTLS or SSL when signing in to the mail server")
            if pw:
                from app.services import vault
                vault.put_secret(SMTP_SECRET, pw)
                meta = vault.load_meta()
                entry = meta.get(SMTP_SECRET, {"created_at": vault.now()})
                entry.update(masked=vault.mask(pw), updated_at=vault.now(),
                             description="Email notifications (SMTP password)")
                meta[SMTP_SECRET] = entry
                vault.save_meta(meta)
            new["email"] = e
        save_settings(new)
        if external:
            from app.services import audit_log
            audit_log.record("notifications.channels", {"slack": bool(new["slack_app"]),
                                                        "email": new["email"]["enabled"]})
        return view()

    class TestBody(BaseModel):
        model_config = ConfigDict(extra="forbid")
        channel: str = Field(pattern="^(slack|email)$")

    @router.post("/test")
    async def test_channel(body: TestBody, request: Request):
        admin(request)
        import asyncio
        await asyncio.to_thread(_deliver, body.channel, settings(), "Test notification",
                                "If you can read this, notifications reach you here.", "info")
        return _status[body.channel]

    return router
