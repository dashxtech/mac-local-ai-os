"""Shared chat logic for the phone channels (iMessage and WhatsApp).

Each channel gives a small adapter (name, how to send, how to remember a
user's engine/conversation) and this module does the rest the same way as
Telegram and Discord: commands, pictures, settings changes that wait for an
OK in the app, chat through the gateway (masking and policies apply) and
Supervisor tasks. Approvals never happen in a chat.
"""
import asyncio
import logging
import time

from fastapi import HTTPException

from app.services import audit_log
from app.services import telegram as tg

log = logging.getLogger(__name__)

PROMPT = ("You are answering in {name} text messages on a phone. Keep answers short and clear. "
          "Plain text only: no Markdown tables, headings or long code unless asked.")


def help_text(name):
    return (f"Mac Local AI OS on {name}\n\n"
            "Just write: I answer with the engine set for you (Auto picks the best one).\n"
            "/agent <task> - give a task to the Supervisor, I report back here\n"
            "/engine - show or change the engine (/engine 2)\n"
            "/new - start a new conversation\n"
            "/status - how the Mac is doing\n"
            "Approvals happen only in the app.")


class Channel:
    """Adapter. Subclasses set name/source/max_len and implement send + update_user."""
    name = "Chat"
    source = "chat"
    max_len = 3000

    async def send_raw(self, to, text):  # pragma: no cover - implemented by the channel
        raise NotImplementedError

    def update_user(self, uid, **fields):  # pragma: no cover
        raise NotImplementedError

    async def send(self, to, text):
        for piece in tg.chunks(text, self.max_len):
            await self.send_raw(to, piece)


_locks = {}
_tasks = set()


async def serve(ch, user, s, to, text, picture=None):
    """One message from an allowed user. picture: (filename, bytes) or None."""
    lock = _locks.setdefault(f"{ch.source}:{user['id']}", asyncio.Lock())
    async with lock:
        await _serve(ch, user, s, to, (text or "").strip(), picture)


async def _serve(ch, user, s, to, text, picture):
    cmd, _, rest = text.partition(" ") if text.startswith(("/", "!")) else ("", "", "")
    cmd = cmd[1:].lower()
    if cmd in ("help", "start"):
        return await ch.send(to, help_text(ch.name))
    if cmd == "new":
        ch.update_user(user["id"], conversation=None)
        return await ch.send(to, "New conversation. What's up?")
    if cmd == "status":
        return await ch.send(to, await asyncio.to_thread(tg.mac_status))
    if cmd == "engine":
        return await _engine(ch, user, s, to, rest.strip())
    if cmd == "agent":
        if not rest.strip():
            return await ch.send(to, "Write the task after /agent, e.g. /agent check my website for broken links")
        task = asyncio.create_task(agent_task(ch, user, to, rest.strip()))
        _tasks.add(task)
        task.add_done_callback(_tasks.discard)
        return
    if cmd and text.startswith("/"):
        return await ch.send(to, "Unknown command. " + help_text(ch.name))

    if picture:
        from app.services import images
        try:
            pic = await asyncio.to_thread(images.store, picture[0], picture[1])
            text = (text or "What is in this picture?") + "\n\n" + pic["marker"]
        except images.ImageError as exc:
            return await ch.send(to, f"Could not read the picture: {exc}")
    if not text:
        return

    from app.services import configurator
    if "<image" not in text and configurator.looks_like_request(text):
        try:
            prop = await configurator.detect(text, ch.source, f"{ch.source}:{user.get('name') or user['id']}")
        except Exception:  # noqa: BLE001
            prop = None
        if prop:
            lines = "\n".join(f"- {c['label']}: {c['show_old']} -> {c['show_new']}" for c in prop["changes"])
            await ch.send(to, "I prepared this settings change:\n" + lines +
                          "\n\nFor safety it is applied only after you approve it in the app (Hub).")
            from app.workflows.notify import notify
            notify("Settings change waits for your OK", lines, "info", "configurator", "hub")
            return

    try:
        reply = await tg.answer(user, text, user.get("engine") or s["engine"], s["masking"], channel=ch.name,
                                prompt=PROMPT.format(name=ch.name),
                                remember=lambda conv: ch.update_user(user["id"], conversation=conv))
    except HTTPException as exc:
        return await ch.send(to, f"Problem: {exc.detail}")
    except Exception as exc:  # noqa: BLE001
        log.warning("%s answer failed: %s", ch.name, exc)
        return await ch.send(to, f"Problem: {str(exc)[:300] or 'Something went wrong'}")
    await ch.send(to, reply if reply.strip() else "(The engine gave no answer.)")


async def _engine(ch, user, s, to, pick):
    items = [e for e in await tg.engines() if e.get("available")]
    mine = user.get("engine") or s["engine"]
    if pick:
        p = pick.lower()
        if p in ("auto", "0"):
            chosen = "auto"
        elif p.isdigit() and 1 <= int(p) <= len(items):
            chosen = items[int(p) - 1]["id"]
        else:
            chosen = next((e["id"] for e in items if p in (e["id"].lower(), e["name"].lower())), None)
        if not chosen:
            return await ch.send(to, "I don't know that engine. Send /engine to see the list.")
        ch.update_user(user["id"], engine=chosen, conversation=None)
        name = "Auto" if chosen == "auto" else next(e["name"] for e in items if e["id"] == chosen)
        return await ch.send(to, f"Engine: {name}. New conversation started.")
    lines = [("> " if mine == "auto" else "  ") + "0. Auto (best engine for each question)"]
    lines += [("> " if e["id"] == mine else "  ") + f"{i}. {e['name']}" for i, e in enumerate(items, 1)]
    await ch.send(to, "Engines (send /engine <number>):\n" + "\n".join(lines))


async def agent_task(ch, user, to, text, poll=5):
    from app.agents import store, tools
    from app.agents.runtime import events, runtime
    agent = store.get_agent("supervisor")
    if not agent or not agent.get("enabled"):
        return await ch.send(to, "The Supervisor agent is switched off in the app.")
    by = f"{ch.source}:{user.get('name') or user['id']}"
    t = store.create_task("supervisor", text, workspace=str(tools.default_workspace("supervisor")), created_by=by)
    audit_log.record("agent.task", {"task": t["id"], "agent": "supervisor", "by": by})
    events.publish("task", task_id=t["id"], agent_id="supervisor", status="queued", title=t["title"], parent_id=None)
    runtime.notify()
    await ch.send(to, f"The Supervisor got the task \"{t['title']}\". I will write here when it is done.")
    told_wait = False
    deadline = time.monotonic() + 3 * 3600
    while time.monotonic() < deadline:
        await asyncio.sleep(poll)
        cur = store.get_task(t["id"]) or {}
        status = cur.get("status")
        if status == "waiting_approval" and not told_wait:
            told_wait = True
            await ch.send(to, "The task waits for your OK in Approvals in the app." + tg.link("Approvals"))
        if status in ("completed", "failed", "cancelled"):
            if status == "completed":
                return await ch.send(to, "Done: " + (cur.get("result") or "the task is finished."))
            return await ch.send(to, f"The task {status}: {cur.get('error') or ''}".strip())
    await ch.send(to, "The task is still running; see Activity & Runs in the app.")
