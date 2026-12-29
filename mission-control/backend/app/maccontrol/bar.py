"""The floating bar (drawn by the helper, opened with a global shortcut).

It only sends text or a short recording. A phrase from commands.py runs at
once; everything else goes to the Hub's chat or to the Supervisor as a task.
Pending OKs of that task can be answered in the bar: it is drawn by the helper
on this Mac and agents cannot control the helper.
"""
import asyncio
import base64
import logging

from fastapi import HTTPException

from app.maccontrol import commands, control, settings as mac_settings
from app.maccontrol.bridge import HelperError, bridge

log = logging.getLogger("maccontrol")
PROMPT = ("The user asks from a small bar on their Mac. Answer in a few short sentences, in the language of the "
          "question. No headings, no tables.")
_chat = {"id": "bar"}         # keeps one conversation while the app runs
FOLLOW_SECONDS = 1800


async def show(ask_id, text, done=True, **more):
    try:
        await bridge.request("bar", ask=ask_id, text=text[:4000], done=done, **more)
    except HelperError:
        pass


async def on_audio(msg):
    from app.services import voice
    ask_id = msg.get("id")
    try:
        got = await voice.transcribe(base64.b64decode(msg.get("wav") or ""))
    except HTTPException as exc:
        return await show(ask_id, str(exc.detail))
    if not got["text"]:
        return await show(ask_id, "I did not hear anything.")
    await show(ask_id, "", done=False, heard=got["text"])
    await on_ask({**msg, "text": got["text"], "spoken": True})


async def on_ask(msg):
    ask_id, text = msg.get("id"), str(msg.get("text") or "").strip()[:20000]
    if not text:
        return
    if mac_settings.load()["voice_commands"]:
        cmd = commands.match(text)
        if cmd:
            try:
                return await show(ask_id, await commands.run(cmd), command=True)
            except control.ControlError as exc:
                return await show(ask_id, str(exc))
    try:
        if msg.get("mode") == "agent":
            await agent_task(ask_id, text)
        else:
            from app.services.telegram import answer
            reply = await answer(_chat, text, "auto", "default", channel="Bar", prompt=PROMPT,
                                 remember=lambda conv: _chat.update(conversation=conv))
            await show(ask_id, reply or "No answer came back.")
    except HTTPException as exc:
        await show(ask_id, str(exc.detail))
    except Exception as exc:  # noqa: BLE001
        log.exception("bar question failed")
        await show(ask_id, f"That did not work: {exc}"[:400])


async def agent_task(ask_id, text):
    """Start a Supervisor job and follow it in the bar."""
    from app.agents import store, tools
    from app.agents.runtime import events, runtime
    agent = store.get_agent("supervisor")
    if not agent or not agent["enabled"]:
        return await show(ask_id, "The Supervisor is switched off.")
    t = store.create_task(agent["id"], text, workspace=agent["workspace"] or str(tools.default_workspace(agent["id"])),
                          created_by="bar", origin="mac")
    q = events.subscribe()
    runtime.notify()
    await show(ask_id, "The Supervisor is on it.", done=False, task_id=t["id"])
    shown = None
    try:
        async with asyncio.timeout(FOLLOW_SECONDS):
            while True:
                try:
                    await asyncio.wait_for(q.get(), 5)
                except asyncio.TimeoutError:
                    pass
                now = store.get_task(t["id"])
                if now is None:
                    return
                if now["status"] in store.TERMINAL:
                    return await show(ask_id, now["result"] or now["error"] or "Stopped.", task_id=t["id"])
                pending = next((a for a in store.list_approvals("pending")
                                if control.root_of(store.get_task(a["task_id"]) or now) == t["id"]), None)
                key = pending["id"] if pending else None
                if key != shown:
                    shown = key
                    await show(ask_id, approval_text(pending) if pending else "Working…", done=False, task_id=t["id"],
                               approval=approval_view(pending))
    except TimeoutError:
        await show(ask_id, "Still working. Open the app to follow it.", task_id=t["id"])
    finally:
        events.unsubscribe(q)


def approval_text(a):
    args = a["args"] or {}
    if a["tool"] == control.HANDOFF:
        return str(args.get("what") or "Do this part yourself, then press Continue.")
    if a["tool"] == control.TOOL:
        return f"{args.get('what')}\n{args.get('app') or ''}".strip()
    return f"An agent wants to use {a['tool'].replace('_', ' ')}. Open the app to see the details."


def approval_view(a):
    if not a:
        return None
    # other tools need the full card (commands, emails...), so the bar only points to it
    return {"id": a["id"], "can_answer": a["tool"] in (control.TOOL, control.HANDOFF),
            "yes": "Continue" if a["tool"] == control.HANDOFF else "Allow"}


def on_decide(msg):
    from app.agents import store
    from app.agents.runtime import runtime
    a = store.get_approval(str(msg.get("approval") or ""))
    if a and a["status"] == "pending" and a["tool"] in (control.TOOL, control.HANDOFF):
        runtime.decide(a["id"], msg.get("ok") is True, "local (bar)")
