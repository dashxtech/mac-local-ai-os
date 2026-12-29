"""Mac control for agents: one app window, every click and keystroke checked.

A step goes through two calls:

* prepare() runs before anything happens. It looks at the window as it is now,
  applies guard.py, and returns the step in the app's own words ("Click
  “Search” in Safari") for the approval card. Nothing the model wrote about a
  step is shown as if it were a fact.
* run() executes. It takes a fresh look, applies guard.py again and finds the
  same control again; if the window changed while the user was deciding, the
  step is refused instead of landing on something else.

There is one session at a time on the whole Mac. It ends with the task, with
Stop, when the helper goes away, or when the app is closed.
"""
import asyncio
import logging
import time
from dataclasses import dataclass, field

from app.agents import store, tools
from app.agents import injection
from app.maccontrol import apps, guard, settings as mac_settings
from app.maccontrol.bridge import HelperError, bridge
from app.services import audit_log

log = logging.getLogger("maccontrol")

TOOL = "mac_control"
HANDOFF = "mac_handoff"
ACTIONS = ("open", "look", "find", "click", "type", "press", "scroll", "wait", "replay", "done")
SETTLE = 0.6             # seconds for the app to react before the next look
MAX_ELEMENTS = 160
MAX_TEXT = 6000          # text of one answer
MAX_MORE = 24_000        # further text (look with offset) while one app is open: protects the token use
OVERLAP = 300            # parts overlap, so an order to the agent cannot hide in the cut between two
HELPER_TEXTS = 600       # the helper lists at most this many pieces of text


class ControlError(tools.ToolError):
    pass


class Handoff(Exception):
    """Sign-in or payment on the screen: the user has to do this part."""

    def __init__(self, kind, reason, app):
        super().__init__(reason)
        self.kind, self.reason, self.app = kind, reason, app


@dataclass
class Session:
    owner: str                    # task id, or "recording:<id>"
    root: str                     # the job Stop cancels
    who: str                      # name shown in the Stop bar
    agent_id: str
    app: str
    bundle: str
    pid: int
    window: int
    title: str = ""
    origin: str = "mac"
    started: float = field(default_factory=time.time)
    last: dict = None             # what the agent saw last (its element numbers)
    doing: str = ""
    private: bool = False         # sign-in or payment on the screen: no live picture
    spots: dict = field(default_factory=dict)
    more: int = 0                 # characters read with offset so far


@dataclass
class Plan:
    args: dict
    ask: bool = False
    always: bool = False          # needs its own OK even when the rest was allowed


session = None
_lock = asyncio.Lock()
_bg = set()
stopped_owners = set()


def background(coro):
    t = asyncio.create_task(coro)
    _bg.add(t)
    t.add_done_callback(_bg.discard)
    return t


# ---- who may use it ------------------------------------------------------------

def request_origin(request):
    """"mac" for the person at this Mac, "remote" for LAN and private access."""
    from app.services import lan, remote_access
    host = request.client.host if request.client else ""
    if host in lan.LOOPBACK and request.headers.get(remote_access.MARKER) != "1":
        return "mac"
    return "remote"


def origin_problem(origin):
    """Why a task or an OK from there may not control this Mac, or None. Only
    known origins pass: chat channels, automations and workflows set none."""
    if origin == "mac":
        return None
    if origin == "remote":
        if mac_settings.load()["remote"]:
            return None
        return ("Mac control over the network is off. Turn on \"Allow from other devices\" in "
                "Settings > Mac control on the Mac itself.")
    return ("Mac control works only for tasks started in the app itself, not from Telegram, Discord, WhatsApp, "
            "iMessage, automations or workflows.")


def check_allowed(origin):
    if not mac_settings.load()["enabled"]:
        raise ControlError("Mac control is off. The user can turn it on in Settings > Mac control.")
    problem = origin_problem(origin)
    if problem:
        raise ControlError(problem)
    if not bridge.connected:
        raise ControlError("The Mac control helper is not running. The user can start it in Settings > Mac control.")


def allow_key(bundle):
    """task_allow entry: "rest of this task" counts only for this app."""
    return f"{TOOL}:{bundle}"


def mine(owner):
    return session is not None and session.owner == owner


def root_of(task):
    t = task
    while t and t.get("parent_id"):
        parent = store.get_task(t["parent_id"])
        if not parent:
            break
        t = parent
    return (t or task)["id"]


# ---- helper calls -----------------------------------------------------------------

async def ask(op, **params):
    try:
        return await bridge.request(op, **params)
    except HelperError as exc:
        raise ControlError(str(exc))


async def other_windows(app, bundle, current=None):
    """What to do instead when a window shows this app itself."""
    try:
        found = await bridge.request("find_app", name=bundle)
    except HelperError:
        return ""
    # titles come from web pages: one that gives orders is not repeated to the agent
    titles = [quoted(str(w.get("title") or "without a title"), 60) for w in usable_windows(found)
              if w.get("id") != current and not injection.scan(str(w.get("title") or ""))[0]][:5]
    if titles:
        return f" Other windows of {app}: {', '.join(titles)}. Use action=open with {app} again and the user picks one."
    return f" {app} has no other window to use: ask the user to open the page in a separate window."


def usable_windows(found):
    return [w for w in found.get("windows") or [] if "mac local ai os" not in str(w.get("title") or "").lower()]


async def look_now(s, hint=True):
    """A fresh picture of the window in words, checked against guard.py."""
    snap = await ask("snapshot", pid=s.pid, window=s.window)
    if snap.get("bundle") != s.bundle:
        raise ControlError(f"{s.app} is no longer the app in that window")
    s.title = (snap.get("window") or {}).get("title") or s.title
    found = guard.check_page(snap)
    s.private = bool(found and found["kind"] != "blocked")
    if found and found["kind"] == "blocked":
        own = hint and guard.is_own_page(snap.get("url") or "", (snap.get("window") or {}).get("title") or "")
        raise ControlError(f"Not allowed: {found['reason']}. Go back or finish the task."
                           + (await other_windows(s.app, s.bundle, s.window) if own else ""))
    if found:
        raise Handoff(found["kind"], found["reason"], s.app)
    return snap


def center(box):
    return box[0] + box[2] / 2, box[1] + box[3] / 2


def row_text(snap, e):
    """Text on the same row: tells ten "Delete" buttons of a list apart."""
    x, y = center(e["box"])
    words = [t["t"] for t in snap.get("texts") or []
             if t.get("box") and abs(center(t["box"])[1] - y) <= max(8, e["box"][3] / 2)]
    return " · ".join(words)[:100]


def describe(snap, e):
    out = {"role": e["role"], "label": e.get("label") or "", "box": e["box"]}
    same = [o for o in snap["elements"] if o["role"] == e["role"] and (o.get("label") or "") == out["label"]]
    if len(same) > 1 or not out["label"]:
        out["near"] = row_text(snap, e)
        out["twins"] = len(same)
    return out


def find_again(snap, target):
    """The same control in a fresh look, or None when it cannot be told for sure."""
    same = [e for e in snap["elements"]
            if e["role"] == target["role"] and (e.get("label") or "") == target["label"]]
    if not same:
        return None
    tx, ty = center(target["box"])
    same.sort(key=lambda e: abs(center(e["box"])[0] - tx) + abs(center(e["box"])[1] - ty))
    best = same[0]
    if len(same) == 1 and target["label"] and not target.get("twins"):
        return best
    dist = abs(center(best["box"])[0] - tx) + abs(center(best["box"])[1] - ty)
    if dist > 15 or row_text(snap, best) != (target.get("near") or ""):
        return None
    return best


def render(snap):
    """What the agent reads."""
    title = (snap.get("window") or {}).get("title") or ""
    lines = [f"App: {snap['app']}" + (f" - window \"{title}\"" if title else "")]
    if snap.get("url"):
        lines.append("Address: " + snap["url"].split("?")[0][:300])
    lines.append("Controls (use their number n):")
    for e in snap["elements"][:MAX_ELEMENTS]:
        line = f"[{e['n']}] {e['role']} \"{(e.get('label') or '')[:100]}\""
        if e.get("value"):
            line += f" = {str(e['value'])[:120]}"
        if not e.get("enabled", True):
            line += " (disabled)"
        if e.get("focused"):
            line += " (focused)"
        lines.append(line)
    if len(snap["elements"]) > MAX_ELEMENTS or snap.get("truncated"):
        lines.append("(more controls not listed: scroll, or use find)")
    text = window_text(snap)
    if text:
        part, start, end = text_part(text, 0)
        lines.append("Text on the screen" + showing(snap, text, start, end) + ":\n" + part)
    return "\n".join(lines)


def window_text(snap):
    return "\n".join(t["t"] for t in snap.get("texts") or [])


def text_part(text, offset, size=MAX_TEXT):
    """-> (part, start, end); ends at a line break when one is near."""
    start, end = min(offset, len(text)), min(offset + size, len(text))
    if end < len(text):
        cut = text.rfind("\n", start + size - 500, end) if size > 1000 else -1
        end = cut if cut > start else end
    return text[start:end], start, end


def showing(snap, text, start, end, left=MAX_MORE):
    """ (characters 1 to 6000 of 14200; how to read on)"""
    full = len(snap.get("texts") or []) >= HELPER_TEXTS
    if start == 0 and end >= len(text) and not full:
        return ""
    out = f" (characters {start + 1} to {end} of {len(text)}"
    if end < len(text):
        out += (f"; for the rest use action=look with offset={max(end - OVERLAP, start + 1)}" if left > 0
                else "; the reading limit for this app is used up, so answer from what you have read and say it is partial")
    elif full:
        out += "; the window has even more text: scroll down and look"
    return out + ")"


def render_more(s, snap, offset):
    """The next part of the text. Control numbers of the last full look stay valid."""
    text = window_text(snap)
    if offset >= len(text):
        return f"No text there: the window has {len(text)} characters of text now. Use action=look without offset."
    if s.more >= MAX_MORE:
        return ("The reading limit for this app is used up. Answer from what you have read and say that the page was "
                "not read to the end.")
    part, start, end = text_part(text, offset, min(MAX_TEXT, MAX_MORE - s.more))
    s.more += len(part)
    where = "Address: " + snap["url"].split("?")[0][:300] + "\n" if snap.get("url") else ""
    return where + "Text on the screen" + showing(snap, text, start, end, MAX_MORE - s.more) + ":\n" + part


# ---- before a step ------------------------------------------------------------------

def element(s, n):
    try:
        n = int(n)
    except (TypeError, ValueError):
        raise ControlError("Give n, the number of the control from your last look")
    if n in s.spots:
        return s.spots[n]
    for e in (s.last or {}).get("elements") or []:
        if e["n"] == n:
            return e
    raise ControlError(f"There is no control {n} in your last look. Call look again.")


def quoted(text, limit=300):
    text = str(text)
    return "“" + (text if len(text) <= limit else text[:limit] + "…") + "”"


def named(target):
    if target["role"] == "spot":
        return f"{quoted(target['label'], 80)} (found in the picture)"
    where = f" in the row {quoted(target['near'], 80)}" if target.get("near") else ""
    return (f"{quoted(target['label'], 80)} ({target['role']})" if target["label"]
            else f"a {target['role']} without a name") + where


async def prepare(owner, origin, args, busy_name=None):
    """-> Plan. Raises ControlError (tell the agent) or Handoff (ask the user)."""
    check_allowed(origin)
    action = str(args.get("action") or "").strip().lower()
    if action not in ACTIONS:
        raise ControlError("action must be one of: " + ", ".join(ACTIONS))
    if session is not None and session.owner != owner:
        raise ControlError(f"{session.who} is controlling {session.app} right now. Only one agent can control this "
                           "Mac at a time: do other work first, or finish and say so.")
    if action == "open":
        return await prepare_open(args)
    if action == "replay" and session is None:
        return prepare_replay(args)
    if session is None:
        raise ControlError("Open an app first: action=open with app")
    s = session
    if action == "done":
        return Plan({"action": "done"})
    snap = await look_now(s)
    if action in ("look", "find", "wait"):
        clean = {"action": action}
        if action == "look" and number(args.get("offset"), 0, 0, 10_000_000):
            clean["offset"] = number(args.get("offset"), 0, 0, 10_000_000)
        if action == "find":
            if not str(args.get("what") or "").strip():
                raise ControlError("Say in what which control to find")
            clean["looking_for"] = str(args["what"]).strip()[:200]
        if action == "wait":
            clean["seconds"] = number(args.get("seconds"), 2, 1, 15)
        return Plan(clean)
    if action == "scroll":
        direction = str(args.get("direction") or "down").lower()
        if direction not in ("up", "down", "left", "right"):
            raise ControlError("direction must be up, down, left or right")
        return Plan({"action": "scroll", "direction": direction, "amount": number(args.get("amount"), 1, 1, 10)})
    if action == "replay":
        return prepare_replay(args)

    base = {"action": action, "app": s.app, "bundle": s.bundle, "window_title": s.title}
    if action == "press":
        key = guard.key_name(args.get("key"))
        if key not in guard.KEYS:
            raise ControlError("That key is not allowed. Allowed: " + ", ".join(sorted(guard.KEYS)))
        focused = next((e for e in snap["elements"] if e.get("focused")), None)
        target = describe(snap, focused) if focused else None
        if key in ("return", "space", "cmd+return") and focused and guard.pay_button(focused.get("label")):
            raise Handoff("payment", f"the next step is {quoted(focused['label'], 60)}", s.app)
        always = guard.consequential("press", target, key=key, bundle=s.bundle)
        if key in ("return", "space") and focused and focused["role"] not in ("text field", "combo box"):
            always = always or guard.consequential("click", target)
        return Plan({**base, "key": key, "target": target,
                     "what": f"Press {key}" + (f" in {named(target)}" if target else "")}, True, always)

    e = element(s, args.get("n"))
    target = e if e["role"] == "spot" else None
    if target is None:
        old = describe(s.last, e)
        now = find_again(snap, old)
        if now is None:
            raise ControlError("The window changed and that control is no longer there. Call look again.")
        if not now.get("enabled", True):
            raise ControlError("That control is disabled right now")
        target = describe(snap, now)
    if guard.pay_button(target["label"]) and action == "click":
        raise Handoff("payment", f"the next step is {quoted(target['label'], 60)}", s.app)
    if action == "click":
        return Plan({**base, "target": target, "what": "Click " + named(target)}, True,
                    guard.consequential("click", target))
    # type
    if target["role"] not in ("text field", "text area", "combo box", "spot"):
        raise ControlError("You can type only into a text field")
    text = str(args.get("text") or "")
    if not text:
        raise ControlError("Missing argument: text")
    if len(text) > 5000:
        raise ControlError("Type at most 5000 characters at once")
    if guard.bad_text(text):
        raise ControlError("Typing code addresses (javascript:, data:) is not allowed")
    if any(ord(c) < 32 and c not in "\n\t" for c in text):
        raise ControlError("The text contains control characters")
    submit = args.get("submit") in (True, "true", 1)
    if "\n" in text and target["role"] != "text area":
        raise ControlError("This field takes one line. Use submit=true to press Enter.")
    if "\n" in text and s.bundle in guard.MESSENGERS:
        raise ControlError("A line break may send the message in this app. Type one line, without line breaks.")
    return Plan({**base, "target": target, "text": text, "submit": submit,
                 "what": f"Type {quoted(text)} into {named(target)}" + (" and press Enter" if submit else "")}, True,
                guard.consequential("type", target, submit=submit, bundle=s.bundle))


def number(value, default, low, high):
    try:
        return max(low, min(high, int(value)))
    except (TypeError, ValueError):
        return default


async def find_app(name):
    """The app with this name, or the only one a short name fits ("Chrome")."""
    try:
        return await bridge.request("find_app", name=name)
    except HelperError as exc:
        if exc.code != "no_app":
            raise ControlError(str(exc))
        fits = await asyncio.to_thread(apps.fitting, name)
        if not fits:
            raise ControlError(str(exc))
    if len(fits) > 1:
        names = [quoted(a["name"], 60) + (" (never controlled by agents)" if guard.blocked_app(a["bundle"]) else "")
                 for a in fits[:apps.MAX_CHOICES]]
        raise ControlError(f"Several apps fit {quoted(name, 60)}: {', '.join(names)}. Use the full name of the one "
                           "the user means; ask the user if you are not sure.")
    return await ask("find_app", name=fits[0]["bundle"])     # the caller checks the app that was found


async def prepare_open(args):
    name = str(args.get("app") or "").strip()
    if not name or len(name) > 100:
        raise ControlError("Missing argument: app (for example Safari)")
    found = await find_app(name)
    why = guard.blocked_app(found.get("bundle"))
    if why:
        raise ControlError(f"{found.get('name') or name} is never controlled by agents: {why}.")
    windows = [{"id": int(w["id"]), "title": str(w.get("title") or "")[:200]} for w in usable_windows(found)][:20]
    if found.get("windows") and not windows:
        raise ControlError(f"The open window of {found['name']} shows Mac Local AI OS itself, which agents never use. "
                           "Ask the user to open the page in a separate window, then use action=open again.")
    return Plan({"action": "open", "app": found["name"], "bundle": found["bundle"], "windows": windows,
                 "window": windows[0]["id"] if windows else None,
                 "what": f"Control {found['name']}: see one window of it, scroll and read. "
                         "Clicks and typing are asked separately."}, True, True)


def prepare_replay(args):
    from app.maccontrol import recordings
    r = recordings.by_name(args.get("name"))
    if r is None:
        names = ", ".join(quoted(x["name"], 60) for x in recordings.load()) or "none"
        raise ControlError("No recording with that name. Saved recordings: " + names)
    why = guard.blocked_app(r["bundle"])
    if why:
        raise ControlError(f"{r['app']} is never controlled by agents: {why}.")
    if any(st.get("ask") for st in r["steps"]):
        raise ControlError("This recording asks the user for text while it runs, so only the user can start it "
                           "(Tools > Methods).")
    return Plan({"action": "replay", "recording": r["id"], "app": r["app"], "bundle": r["bundle"],
                 "steps": [recordings.step_text(st) for st in r["steps"]],
                 "what": f"Replay {quoted(r['name'], 80)} in {r['app']}: {len(r['steps'])} steps"}, True, True)


# ---- doing it ------------------------------------------------------------------------

async def begin(owner, root, who, agent_id, origin, bundle, window=None):
    """Bring the app up and take the one window."""
    global session
    async with _lock:
        if session is not None and session.owner != owner:
            raise ControlError(f"{session.who} is controlling {session.app} right now")
        got = await ask("begin", bundle=bundle, window=window, who=who, timeout=30)
        if got.get("bundle") != bundle:
            await ask("end")
            raise ControlError("A different app opened")
        stopped_owners.discard(owner)
        session = Session(owner=owner, root=root, who=who, agent_id=agent_id, origin=origin, app=got["app"],
                          bundle=bundle, pid=int(got["pid"]), window=int(got["window"]), title=got.get("title") or "")
    audit_log.record("mac.begin", {"owner": owner, "app": session.app, "agent": agent_id})
    publish()
    return session


async def end(owner=None):
    global session
    if session is None or (owner and session.owner != owner):
        return
    s, session = session, None
    audit_log.record("mac.end", {"owner": s.owner, "app": s.app})
    publish()
    try:
        await bridge.request("end", timeout=5)
    except HelperError:
        pass


def end_soon(owner):
    """Task ended (called from sync code)."""
    if mine(owner):
        try:
            background(end(owner))
        except RuntimeError:       # no event loop (tests, shutdown)
            pass


async def stop(by="you"):
    """Stop button, shortcut or a lost helper: nothing more happens on this Mac."""
    from app.agents.runtime import runtime
    from app.maccontrol import recordings
    s = session
    if s is None:
        return False
    stopped_owners.add(s.owner)
    await end()
    audit_log.record("mac.stop", {"owner": s.owner, "app": s.app, "by": by})
    recordings.stop_replay()
    if not s.owner.startswith("recording:"):
        runtime.cancel(s.root, by=f"{by} (Stop, Mac control)")
    return True


def publish():
    from app.agents.runtime import events
    events.publish("mac", active=session is not None)


def note(owner, text, **more):
    """One line in the agent's log, and what Bot City shows."""
    from app.agents.runtime import step
    if session:
        session.doing = text
    if not owner.startswith("recording:"):
        step(owner, "mac", text=text, app=session.app if session else more.get("app"), **more)
    publish()


async def act(s, action, target=None, text=None, submit=False, key=None, direction=None, amount=1):
    """One physical step on a fresh, checked look."""
    snap = await look_now(s)
    if s is not session:
        raise ControlError("Stopped")
    if action == "scroll":
        await ask("scroll", pid=s.pid, window=s.window, direction=direction, amount=amount)
        return
    if action == "press":
        focused = next((e for e in snap["elements"] if e.get("focused")), None)
        if target:
            again = find_again(snap, target)
            if again is None or not again.get("focused"):
                raise ControlError("The cursor is somewhere else now, so the key was not pressed. Call look again.")
        elif focused and key not in guard.SAFE_KEYS:
            raise ControlError("The cursor is somewhere else now, so the key was not pressed. Call look again.")
        await ask("press", pid=s.pid, window=s.window, key=key)
        return
    if target["role"] == "spot":
        shot = await ask("patch", pid=s.pid, window=s.window, x=target["point"][0], y=target["point"][1])
        if not same_patch(shot.get("patch"), target.get("patch")):
            raise ControlError("The window changed, so nothing was clicked. Use find again.")
        await ask("click_at", pid=s.pid, window=s.window, x=target["point"][0], y=target["point"][1])
        if action == "type":
            await asyncio.sleep(0.2)
            await look_now(s)
            await ask("type_focused", pid=s.pid, window=s.window, text=text, submit=submit)
        return
    e = find_again(snap, target)
    if e is None:
        raise ControlError("The window changed while waiting and that control is no longer there, so nothing was "
                           "done. Call look again.")
    # the helper refuses when element n of this snapshot is not this control any more
    params = {"pid": s.pid, "window": s.window, "snapshot": snap.get("id"), "n": e["n"], "role": e["role"],
              "label": e.get("label") or ""}
    if action == "click":
        await ask("click", **params)
    else:
        await ask("type", **params, text=text, submit=submit)


def same_patch(a, b):
    if not a or not b or len(a) != len(b):
        return False
    return sum(abs(x - y) for x, y in zip(a, b)) / len(a) <= 12


async def after(s):
    """Look again after a step. Sign-in and payment pages are never described."""
    await asyncio.sleep(SETTLE)
    try:
        s.last = await look_now(s)
        s.spots = {}
        return render(s.last)
    except Handoff as h:
        return (f"Done, and now {h.reason}. You cannot see or use this part. Call mac_control with action=look: "
                "the user is asked to take over, and you continue when they are done.")


async def run(task, agent, args):
    """Execute a prepared step (called by the runtime, after any approval)."""
    owner, origin = task["id"], task.get("origin")
    check_allowed(origin)
    action = args.get("action")
    if action == "open":
        if mine(owner):
            await end(owner)
        s = await begin(owner, root_of(task), agent["name"], agent["id"], origin, args["bundle"], args.get("window"))
        note(owner, f"opens {s.app}")
        return "Opened. " + await after(s)
    if action == "replay":
        from app.maccontrol import recordings
        return await recordings.run_for_agent(task, agent, args)
    if not mine(owner):
        raise ControlError("The app is not open for you any more (stopped or restarted). Use action=open again.")
    s = session
    try:
        if action == "done":
            note(owner, f"finished with {s.app}")
            await end(owner)
            return "The app is released."
        if action == "wait":
            await asyncio.sleep(args["seconds"])
            return await after(s)
        if action == "look":
            if args.get("offset"):
                note(owner, f"reads on in {s.app}")
                return render_more(s, await look_now(s), args["offset"])
            note(owner, f"looks at {s.app}")
            s.last, s.spots = await look_now(s), {}
            return render(s.last)
        if action == "find":
            from app.maccontrol import vision
            note(owner, f"looks for {quoted(args['looking_for'], 60)} in the picture of {s.app}")
            snap = await look_now(s)
            spot = await vision.find(s, agent, task, args["looking_for"])
            n = 1000 + len(s.spots)
            s.spots[n] = spot
            s.last = snap
            return f"Found: [{n}] {spot['label']}. Use n={n} to click it (the user is always asked)."
        if action == "scroll":
            note(owner, f"scrolls {args['direction']} in {s.app}")
            await act(s, "scroll", direction=args["direction"], amount=args["amount"])
            return await after(s)
        verb = {"click": "clicks", "type": "types into", "press": "presses " + str(args.get("key") or "")}[action]
        target = args.get("target")
        note(owner, " ".join(x for x in (verb, named(target) if target and action != "press" else "", "in", s.app) if x),
             action=action, point=point_of(target))
        await act(s, action, target, args.get("text"), args.get("submit"), args.get("key"))
        return "Done. " + await after(s)
    except Handoff as h:
        return (f"Not done: {h.reason}. You cannot see or use this part. Call mac_control with action=look: the user "
                "is asked to take over, and you continue when they are done.")


def point_of(target):
    if not target:
        return None
    return [round(v) for v in (target.get("point") or center(target["box"]))]


# ---- live view ------------------------------------------------------------------------

def state():
    from app.maccontrol import recordings
    s = session
    out = {"active": s is not None, "replay": recordings.replay_view(), "recording": recordings.recording_view()}
    if s:
        out.update({"who": s.who, "agent_id": s.agent_id, "app": s.app, "title": "" if s.private else s.title,
                    "doing": s.doing, "since": s.started, "private": s.private,
                    "task_id": None if s.owner.startswith("recording:") else s.owner})
    return out


async def picture(width=900):
    """JPEG of the one window for the live view; None while a sign-in or payment page is open."""
    s = session
    if s is None:
        return None
    try:
        await look_now(s, hint=False)          # checked every time: the page may have changed since the last step
    except (Handoff, ControlError):
        return None
    shot = await ask("screenshot", pid=s.pid, window=s.window, width=width)
    # a page may have become a sign-in page between the check and the picture
    try:
        await look_now(s, hint=False)
    except (Handoff, ControlError):
        return None
    return shot.get("jpeg") if s is session else None
