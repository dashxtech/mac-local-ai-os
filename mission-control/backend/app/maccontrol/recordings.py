"""Show a task once, replay it later without a model (data/mac-recordings.json).

While recording, the helper reports clicks and typed text in the one chosen
window. What is typed on a sign-in or payment page is never kept: such a step
becomes "you do this part". On replay each step waits for its control to
appear, and the replay stops and says which step failed when it does not.
"""
import asyncio
import json
import os
import time
import uuid
from datetime import datetime, timezone

from app.core.config import DATA_DIR
from app.maccontrol import control, guard
from app.services import audit_log

FILE = DATA_DIR / "mac-recordings.json"
WAIT_SECONDS = 8
MAX_STEPS = 100
MAX_RECORDINGS = 200

draft = None              # recording in progress: {app, bundle, steps}
replay = None             # {id, name, app, index, total, status, message, step, origin, answer}
_task = None
_events = asyncio.Lock()


def load():
    try:
        d = json.loads(FILE.read_text())
        return d if isinstance(d, list) else []
    except (OSError, ValueError):
        return []


def save(items):
    FILE.parent.mkdir(parents=True, exist_ok=True)
    tmp = FILE.with_suffix(".tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        json.dump(items, f, ensure_ascii=False, indent=1)
    os.replace(tmp, FILE)


def get(rid):
    return next((r for r in load() if r["id"] == rid), None)


def by_name(name):
    name = str(name or "").strip().lower()
    return next((r for r in load() if name and name in (r["id"], r["name"].lower())), None)


def step_text(st):
    if st["kind"] == "handoff":
        return "You sign in or pay yourself"
    if st["kind"] == "key":
        return f"Press {st['key']}"
    if st["kind"] == "type":
        what = "text you give each time" if st.get("ask") else control.quoted(st.get("text") or "", 80)
        return f"Type {what} into {control.named(st['target'])}"
    return "Click " + control.named(st["target"])


# ---- recording --------------------------------------------------------------------

async def start(app, window=None, origin="mac"):
    global draft
    control.check_allowed(origin)
    if origin != "mac":
        raise control.ControlError("Record on the Mac itself: it watches what you do there")
    if draft or replay_running() or control.session:
        raise control.ControlError("Mac control is busy. Stop what is running first.")
    plan = await control.prepare_open({"app": app})
    a = plan.args
    ids = [w["id"] for w in a["windows"]]
    if window is not None and window not in ids:
        raise control.ControlError("That window is closed. Pick another one.")
    s = await control.begin("recording:new", "recording:new", "Recording", "", origin, a["bundle"],
                            window or a["window"])
    draft = {"app": s.app, "bundle": s.bundle, "steps": [], "started": time.time()}
    try:
        await control.ask("record", on=True, pid=s.pid, window=s.window)
    except control.ControlError:
        await cancel()
        raise
    return recording_view()


async def on_recorded(st):
    """One event from the helper."""
    async with _events:
        s = control.session
        if draft is None or s is None or len(draft["steps"]) >= MAX_STEPS:
            return
        private = bool(st.get("secret"))
        try:
            await control.look_now(s)
        except control.Handoff:
            private = True
        except control.ControlError:
            await cancel()
            return
        if draft is None:
            return
        steps = draft["steps"]
        kind = st.get("kind")
        t = st.get("target") or {}
        target = {"role": str(t.get("role") or "")[:40], "label": str(t.get("label") or "")[:200],
                  "box": [float(v) for v in (t.get("box") or [0, 0, 0, 0])][:4]}
        if private and kind != "click":
            if not steps or steps[-1]["kind"] != "handoff":
                steps.append({"kind": "handoff"})
        elif kind == "click" and target["role"]:
            steps.append({"kind": "click", "target": target})
        elif kind == "type" and st.get("text"):
            steps.append({"kind": "type", "target": target, "text": str(st["text"])[:5000], "ask": False})
        elif kind == "key" and guard.key_name(st.get("key")) in guard.KEYS:
            steps.append({"kind": "key", "key": guard.key_name(st["key"])})
        control.publish()


async def finish(name):
    """Stop and keep the recording."""
    global draft
    if draft is None:
        raise control.ControlError("Nothing is being recorded")
    try:
        await control.ask("record", on=False)      # flushes text typed last
    except control.ControlError:
        pass
    await asyncio.sleep(0.2)
    async with _events:
        d, draft = draft, None
    await control.end("recording:new")
    if not d or not d["steps"]:
        raise control.ControlError("No clicks or typing were seen, so nothing was saved")
    items = load()
    if len(items) >= MAX_RECORDINGS:
        raise control.ControlError("There are 200 recordings already. Delete some first.")
    taken = {r["name"].lower() for r in items}
    base = name = (name or "").strip()[:80] or f"{d['app']} recording"
    n = 2
    while name.lower() in taken:
        name, n = f"{base} {n}", n + 1
    r = {"id": uuid.uuid4().hex[:10], "name": name, "app": d["app"], "bundle": d["bundle"], "steps": d["steps"],
         "created_at": datetime.now(timezone.utc).isoformat(), "runs": 0, "last_run": None, "last_ok": None}
    save([*items, r])
    audit_log.record("mac.recorded", {"recording": r["id"], "app": r["app"], "steps": len(r["steps"])})
    return r


async def cancel():
    global draft
    if draft is None:
        return
    draft = None
    try:
        await control.ask("record", on=False)
    except control.ControlError:
        pass
    await control.end("recording:new")


def recording_view():
    if draft is None:
        return None
    return {"app": draft["app"], "steps": [step_text(s) for s in draft["steps"]]}


# ---- replay -----------------------------------------------------------------------

def replay_running():
    return replay is not None and replay["status"] in ("running", "confirm", "handoff", "input")


def replay_view():
    return {k: v for k, v in replay.items() if k != "answer"} if replay else None


async def wait_for(s, target):
    """The step's control, as soon as the window shows it."""
    until = time.monotonic() + WAIT_SECONDS
    while True:
        snap = await control.look_now(s)
        same = [e for e in snap["elements"] if e["role"] == target["role"] and (e.get("label") or "") == target["label"]
                and e.get("enabled", True)]
        if len(same) == 1 and target["label"]:
            return control.describe(snap, same[0])
        tx, ty = control.center(target["box"])
        near = [e for e in same if sum(abs(a - b) for a, b in zip(control.center(e["box"]), (tx, ty))) <= 15]
        if len(near) == 1:
            return control.describe(snap, near[0])
        if time.monotonic() > until:
            raise control.ControlError(f"{control.named(target)} did not appear")
        await asyncio.sleep(0.5)


async def one_step(s, st, ask_first):
    """Do one step. ask_first(text) is awaited before a step with consequences."""
    if st["kind"] == "handoff":
        try:
            await control.look_now(s)
        except control.Handoff:
            raise
        return                      # already signed in
    if st["kind"] == "key":
        snap = await control.look_now(s)
        focused = next((e for e in snap["elements"] if e.get("focused")), None)
        target = control.describe(snap, focused) if focused else None
        if focused and guard.pay_button(focused.get("label")):
            raise control.Handoff("payment", f"the next step is {control.quoted(focused['label'], 60)}", s.app)
        danger = guard.consequential("press", target, key=st["key"], bundle=s.bundle)
        if st["key"] in ("return", "space") and focused and focused["role"] not in ("text field", "combo box"):
            danger = danger or guard.consequential("click", target)
        if danger:
            await ask_first(step_text(st))
        await control.act(s, "press", target, key=st["key"])
        return
    target = await wait_for(s, st["target"])
    if st["kind"] == "click":
        if guard.pay_button(target["label"]):
            raise control.Handoff("payment", f"the next step is {control.quoted(target['label'], 60)}", s.app)
        if guard.consequential("click", target):
            await ask_first(step_text(st))
        await control.act(s, "click", target)
        return
    text = st.get("text") or ""
    if guard.bad_text(text):
        raise control.ControlError("Typing code addresses is not allowed")
    if "\n" in text and (s.bundle in guard.MESSENGERS or target["role"] != "text area"):
        raise control.ControlError("The text has line breaks, which could send it")
    await control.act(s, "type", target, text=text)


async def run_replay(r, origin):
    """The user pressed Replay."""
    global replay
    owner = f"recording:{r['id']}"
    me = replay
    ok = False

    async def pause(status, message):
        me.update(status=status, message=message, answer=asyncio.get_running_loop().create_future())
        control.publish()
        value = await me["answer"]
        me.update(status="running", message="", answer=None)
        control.publish()
        return value

    try:
        s = await control.begin(owner, owner, f"Replay: {r['name']}", "", origin, r["bundle"])
        await asyncio.sleep(control.SETTLE)
        for i, st in enumerate(r["steps"]):
            me.update(index=i + 1, step=step_text(st))
            control.note(owner, step_text(st))
            if st["kind"] == "type" and st.get("ask"):
                st = {**st, "text": await pause("input", f"What should be typed into {control.named(st['target'])}?")}
            while True:
                try:
                    await one_step(s, st, lambda text: pause("confirm", text))
                    break
                except control.Handoff as h:
                    paying = h.reason.startswith("the next step is")
                    await pause("handoff", f"Do this part yourself: {h.reason}. Then press Continue.")
                    if paying:
                        break       # the user pressed that button, not the replay
            await asyncio.sleep(control.SETTLE)
        ok = True
        me.update(status="done", message="All steps done")
    except control.ControlError as exc:
        me.update(status="failed", message=f"Stopped at step {me['index']} of {me['total']} ({me['step']}): {exc}")
    except asyncio.CancelledError:
        me.update(status="failed", message="Stopped by you")
    finally:
        await control.end(owner)
        items = load()
        for x in items:
            if x["id"] == r["id"]:
                x.update(runs=x.get("runs", 0) + 1, last_run=datetime.now(timezone.utc).isoformat(), last_ok=ok)
        save(items)
        audit_log.record("mac.replay", {"recording": r["id"], "ok": ok})
        control.publish()


def start_replay(rid, origin):
    global replay, _task
    control.check_allowed(origin)
    r = get(rid)
    if r is None:
        raise control.ControlError("Recording not found")
    why = guard.blocked_app(r["bundle"])
    if why:
        raise control.ControlError(f"{r['app']} is never controlled: {why}")
    if draft or replay_running() or control.session:
        raise control.ControlError("Mac control is busy. Stop what is running first.")
    replay = {"id": rid, "name": r["name"], "app": r["app"], "index": 0, "total": len(r["steps"]), "step": "",
              "status": "running", "message": "", "answer": None}
    _task = asyncio.create_task(run_replay(r, origin))
    return replay_view()


def answer(value=None):
    """Continue after a confirm, a hand-over or a question for text."""
    fut = replay.get("answer") if replay else None
    if fut is None or fut.done():
        raise control.ControlError("The replay is not waiting for you")
    if replay["status"] == "input" and not str(value or "").strip():
        raise control.ControlError("Write the text first")
    fut.set_result(str(value or ""))


def stop_replay():
    if _task and not _task.done():
        _task.cancel()
    if draft is not None:
        control.background(cancel())


class NeedsAgent(Exception):
    pass


async def run_for_agent(task, agent, args):
    """An agent replays a recording after the user approved the list of steps. It
    stops before every step that needs its own OK."""
    r = get(args.get("recording"))
    if r is None or [step_text(st) for st in r["steps"]] != args.get("steps"):
        raise control.ControlError("The recording was changed after the OK. Ask again.")
    owner = task["id"]
    if not control.mine(owner) or control.session.bundle != r["bundle"]:
        await control.end(owner)
        await control.begin(owner, control.root_of(task), agent["name"], agent["id"], task.get("origin"), r["bundle"])
        await asyncio.sleep(control.SETTLE)
    s = control.session

    async def refuse(text):
        raise NeedsAgent(text)

    for i, st in enumerate(r["steps"], 1):
        control.note(owner, f"replays step {i} of {len(r['steps'])}: {step_text(st)}")
        try:
            await one_step(s, st, refuse)
        except NeedsAgent:
            return (f"Steps 1-{i - 1} are done. Step {i} ({step_text(st)}) needs its own OK: do it with a single "
                    "click / press.\n" + await control.after(s))
        except control.Handoff as h:
            return (f"Steps 1-{i - 1} are done. Now {h.reason}. Call mac_control with action=look: the user is asked "
                    "to take over.")
        except control.ControlError as exc:
            raise control.ControlError(f"Stopped at step {i} ({step_text(st)}): {exc}")
        await asyncio.sleep(control.SETTLE)
    return f"All {len(r['steps'])} steps are done. " + await control.after(s)
