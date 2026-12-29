"""Browser for agents: a real (headless) Chrome the agent can read and use.

Pages built with JavaScript, search forms, "load more" buttons and logins
behind several clicks do not work with http_get. This drives the Chrome,
Chromium, Edge or Brave already installed on the Mac through the Chrome
DevTools Protocol (a local websocket), so nothing new needs installing.

Safety:
* a fresh, empty browser profile per session (no cookies, logins, history or
  extensions of yours), deleted when the session closes;
* every request the page makes is checked first: only public http(s)
  addresses, never localhost, your LAN, file:// or chrome://;
* downloads, pop-up dialogs, notifications, camera and microphone are off;
* reading (open, read, follow a link, scroll, back, screenshot) is the tool
  `browse` (risk "network", like http_get); doing something on a page
  (click a button, type, press a key, pick an option) is `browser_act`
  (risk "act"), which waits for your OK (you can approve it for the rest of
  the task in Approvals);
* a session closes when the task ends or after a few idle minutes.
"""
import asyncio
import base64
import contextlib
import ipaddress
import json
import logging
import os
import shutil
import socket
import sys
import tempfile
import time
from pathlib import Path
from urllib.parse import urlparse

log = logging.getLogger(__name__)

IDLE_SECONDS = 300
MAX_SESSIONS = 3
LOAD_WAIT = 15
OPEN_WAIT = 10
TEXT_LIMIT = 9000
MAX_ELEMENTS = 120
WIDTH, HEIGHT = 1280, 900
CANDIDATES = {
    "darwin": ["/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
               "/Applications/Chromium.app/Contents/MacOS/Chromium",
               "/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge",
               "/Applications/Brave Browser.app/Contents/MacOS/Brave Browser",
               "~/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"],
    "linux": ["google-chrome", "google-chrome-stable", "chromium", "chromium-browser", "microsoft-edge"],
}
KEYS = {"Enter": (13, "\r"), "Tab": (9, ""), "Escape": (27, ""), "Backspace": (8, ""),
        "ArrowDown": (40, ""), "ArrowUp": (38, ""), "ArrowLeft": (37, ""), "ArrowRight": (39, ""),
        "PageDown": (34, ""), "PageUp": (33, ""), "Space": (32, " ")}

connect = None          # tests: fake websocket connect(url)
launcher = None         # tests: async fn() -> (ws_url, cleanup)
resolve = None          # tests: fn(host) -> list of IP strings

_sessions = {}
_lock = asyncio.Lock()


class BrowserError(Exception):
    pass


# ---- finding and starting Chrome -------------------------------------------------------

def find_browser():
    env = os.environ.get("LOCAL_AI_BROWSER")
    if env and Path(env).exists():
        return env
    for c in CANDIDATES.get(sys.platform, CANDIDATES["linux"]):
        p = Path(c).expanduser()
        if p.is_absolute():
            if p.exists():
                return str(p)
        elif shutil.which(c):
            return shutil.which(c)
    return None


def available():
    return launcher is not None or find_browser() is not None


def app_bundle(exe):
    """macOS: the .app folder of a browser executable (…/X.app/Contents/MacOS/X), else None."""
    if sys.platform != "darwin" or os.environ.get("LOCAL_AI_BROWSER_DIRECT"):
        return None
    p = Path(exe)
    if len(p.parents) >= 3 and p.parent.name == "MacOS" and p.parents[1].name == "Contents" \
            and p.parents[2].suffix == ".app" and Path("/usr/bin/open").exists():
        return str(p.parents[2])
    return None


def _stop_by_profile(profile):
    """Stop the browser started through Launch Services: it is found by its own
    temporary profile folder, so no other browser window is ever touched."""
    import psutil
    mark = f"--user-data-dir={profile}"
    procs = []
    for pr in psutil.process_iter(["cmdline"]):
        with contextlib.suppress(psutil.Error, TypeError):
            if mark in (pr.info["cmdline"] or []):
                procs.append(pr)
    for pr in procs:
        with contextlib.suppress(psutil.Error):
            pr.terminate()
    _gone, alive = psutil.wait_procs(procs, timeout=5)
    for pr in alive:
        with contextlib.suppress(psutil.Error):
            pr.kill()


async def _launch():
    exe = find_browser()
    if not exe:
        raise BrowserError("No Chrome-based browser found. Install Google Chrome (or Chromium, Edge, Brave) "
                           "to let agents use a browser.")
    profile = tempfile.mkdtemp(prefix="laios-browser-")
    args = [exe, "--headless=new", "--remote-debugging-port=0", "--remote-debugging-address=127.0.0.1",
            f"--user-data-dir={profile}", "--no-first-run", "--no-default-browser-check",
            "--disable-extensions", "--disable-sync", "--disable-background-networking",
            "--disable-component-update", "--disable-default-apps", "--disable-domain-reliability",
            "--disable-client-side-phishing-detection", "--disable-breakpad", "--no-pings", "--metrics-recording-only",
            "--disable-features=Translate,MediaRouter,OptimizationHints",
            "--deny-permission-prompts", "--mute-audio", "--password-store=basic", "--use-mock-keychain",
            f"--window-size={WIDTH},{HEIGHT}", "about:blank"]
    if sys.platform.startswith("linux") and hasattr(os, "geteuid") and os.geteuid() == 0:
        args.insert(1, "--no-sandbox")
    bundle = app_bundle(exe)
    if bundle:
        # macOS: start the browser through Launch Services, so it runs as its own
        # app. Started directly, macOS counts the browser's reads of its own app
        # group folder as this app (python) reading another app's data and shows
        # "python3.13 was prevented from accessing data from other apps".
        proc = await asyncio.create_subprocess_exec(
            "/usr/bin/open", "-n", "-g", "-j", "-a", bundle, "--args", *args[1:],
            stdin=asyncio.subprocess.DEVNULL, stdout=asyncio.subprocess.DEVNULL,
            stderr=asyncio.subprocess.DEVNULL)
        # `open` may never return (seen on a Mac without a normal desktop session). The wait
        # for the browser's port below tells whether it really runs.
        failed = False
        try:
            failed = await asyncio.wait_for(proc.wait(), OPEN_WAIT) != 0
        except TimeoutError:
            with contextlib.suppress(ProcessLookupError):
                proc.kill()
        if failed:
            shutil.rmtree(profile, ignore_errors=True)
            raise BrowserError("macOS could not open the browser")
        proc = None
    else:
        proc = await asyncio.create_subprocess_exec(*args, stdin=asyncio.subprocess.DEVNULL,
                                                    stdout=asyncio.subprocess.DEVNULL,
                                                    stderr=asyncio.subprocess.DEVNULL, start_new_session=True)

    async def cleanup():
        if proc is None:
            await asyncio.to_thread(_stop_by_profile, profile)
        else:
            with contextlib.suppress(ProcessLookupError):
                proc.terminate()
            with contextlib.suppress(Exception):
                await asyncio.wait_for(proc.wait(), 5)
            if proc.returncode is None:
                with contextlib.suppress(ProcessLookupError):
                    proc.kill()
        shutil.rmtree(profile, ignore_errors=True)      # our own temporary profile only

    port_file = Path(profile) / "DevToolsActivePort"
    deadline = time.monotonic() + 20
    while time.monotonic() < deadline:
        if proc is not None and proc.returncode is not None:
            await cleanup()
            raise BrowserError("The browser stopped right after starting")
        if port_file.exists():
            lines = port_file.read_text().split("\n")
            if len(lines) >= 2 and lines[0].strip().isdigit():
                return f"ws://127.0.0.1:{lines[0].strip()}{lines[1].strip()}", cleanup
        await asyncio.sleep(0.1)
    await cleanup()
    raise BrowserError("The browser did not start in time")


def _connect(url):
    if connect is not None:
        return connect(url)
    from websockets.asyncio.client import connect as ws_connect
    return ws_connect(url, max_size=2 ** 26, open_timeout=15, ping_interval=None)


# ---- network guard ------------------------------------------------------------------------

_host_ok = {}


def _public_host(host):
    host = (host or "").strip("[]").lower()
    if not host or host == "localhost" or host.endswith((".local", ".localhost", ".internal", ".lan", ".home.arpa")):
        return False
    hit = _host_ok.get(host)
    if hit and time.monotonic() - hit[1] < 300:
        return hit[0]
    try:
        ips = resolve(host) if resolve else [i[4][0] for i in socket.getaddrinfo(host, None)]
        ok = bool(ips)
        for ip in ips:
            a = ipaddress.ip_address(ip.split("%")[0])
            if a.is_loopback or a.is_private or a.is_link_local or a.is_reserved or a.is_multicast or a.is_unspecified:
                ok = False
    except (OSError, ValueError):
        ok = False
    _host_ok[host] = (ok, time.monotonic())
    return ok


def url_allowed(url):
    p = urlparse(url)
    if p.scheme in ("data", "blob", "about"):
        return p.scheme != "about" or url in ("about:blank", "about:srcdoc")
    if p.scheme not in ("http", "https"):
        return False
    return _public_host(p.hostname)


# ---- one browser session ---------------------------------------------------------------------

SNAPSHOT_JS = r"""
(() => {
  const max = %d, limit = %d;
  document.querySelectorAll('[data-laios-n]').forEach(e => e.removeAttribute('data-laios-n'));
  const sel = 'a[href], button, input:not([type=hidden]), select, textarea, summary, [role=button], [role=link], [role=tab], [role=menuitem], [role=checkbox], [contenteditable=true], [onclick]';
  const out = [];
  let n = 0;
  for (const el of document.querySelectorAll(sel)) {
    if (n >= max) break;
    const r = el.getBoundingClientRect();
    const st = getComputedStyle(el);
    if (r.width < 2 || r.height < 2 || st.visibility === 'hidden' || st.display === 'none') continue;
    n += 1;
    el.setAttribute('data-laios-n', String(n));
    const tag = el.tagName.toLowerCase();
    let label = (el.getAttribute('aria-label') || el.innerText || el.value || el.getAttribute('placeholder') ||
                 el.getAttribute('title') || el.getAttribute('name') || el.getAttribute('alt') || '').trim().replace(/\s+/g, ' ');
    if (!label && el.id) { const l = document.querySelector('label[for="' + CSS.escape(el.id) + '"]'); if (l) label = l.innerText.trim(); }
    const item = {n, tag, label: label.slice(0, 80)};
    if (tag === 'a') item.href = el.href.slice(0, 200);
    if (tag === 'input') { item.type = el.type; if (el.type !== 'password') item.value = (el.value || '').slice(0, 60); }
    if (tag === 'select') item.options = Array.from(el.options).slice(0, 15).map(o => o.text.trim().slice(0, 40));
    if (r.bottom < 0 || r.top > innerHeight) item.offscreen = true;
    out.push(item);
  }
  const text = (document.body ? document.body.innerText : '').replace(/\n\s*\n+/g, '\n\n').trim();
  return JSON.stringify({url: location.href, title: document.title, text: text.slice(0, limit), more: text.length > limit,
                         elements: out, scroll: Math.round(scrollY), height: Math.round(document.documentElement.scrollHeight)});
})()
""" % (MAX_ELEMENTS, TEXT_LIMIT)


class Session:
    def __init__(self, key):
        self.key = key
        self.ws = None
        self.cm = None
        self.cleanup = None
        self.sid = None
        self.next_id = 0
        self.pending = {}
        self.reader = None
        self.used = time.monotonic()
        self.blocked = []
        self.shots = 0
        self.jobs = set()

    async def start(self):
        ws_url, self.cleanup = await (launcher() if launcher else _launch())
        try:
            self.cm = _connect(ws_url)
            self.ws = await self.cm.__aenter__()
            self.reader = asyncio.create_task(self._read())
            target = await self.send("Target.createTarget", {"url": "about:blank"})
            att = await self.send("Target.attachToTarget", {"targetId": target["targetId"], "flatten": True})
            self.sid = att["sessionId"]
            with contextlib.suppress(BrowserError):
                await self.send("Browser.setDownloadBehavior", {"behavior": "deny"}, session=False)
            await self.send("Fetch.enable", {"patterns": [{"urlPattern": "*"}]})
            await self.send("Target.setAutoAttach", {"autoAttach": True, "waitForDebuggerOnStart": True, "flatten": True})
            await self.send("Page.enable")
            await self.send("Emulation.setDeviceMetricsOverride",
                            {"width": WIDTH, "height": HEIGHT, "deviceScaleFactor": 1, "mobile": False})
        except Exception:
            await self.close()
            raise

    async def _read(self):
        try:
            async for raw in self.ws:
                msg = json.loads(raw)
                if "id" in msg:
                    fut = self.pending.pop(msg["id"], None)
                    if fut and not fut.done():
                        fut.set_result(msg)
                    continue
                method, params = msg.get("method"), msg.get("params") or {}
                sid = msg.get("sessionId") or self.sid
                if method == "Fetch.requestPaused":
                    self._spawn(self._guard(params, sid))
                elif method == "Target.attachedToTarget":
                    self._spawn(self._child(params))
                elif method == "Page.javascriptDialogOpening":
                    self._spawn(self.send("Page.handleJavaScriptDialog", {"accept": False}, session=sid))
        except Exception as exc:  # noqa: BLE001 - socket closed
            log.debug("browser reader stopped: %s", exc)
        finally:
            for fut in self.pending.values():
                if not fut.done():
                    fut.set_exception(BrowserError("The browser closed"))
            self.pending.clear()

    def _spawn(self, coro):
        task = asyncio.create_task(coro)
        self.jobs.add(task)
        task.add_done_callback(self.jobs.discard)

    async def _guard(self, p, sid):
        url = (p.get("request") or {}).get("url", "")
        ok = await asyncio.to_thread(url_allowed, url)
        with contextlib.suppress(BrowserError):
            if ok:
                await self.send("Fetch.continueRequest", {"requestId": p["requestId"]}, session=sid)
            else:
                if len(self.blocked) < 20:
                    self.blocked.append(url[:120])
                await self.send("Fetch.failRequest", {"requestId": p["requestId"], "errorReason": "BlockedByClient"},
                                session=sid)

    async def _child(self, p):
        """Frames from other sites and workers run as their own targets: guard them too, then let them run."""
        sid = p.get("sessionId")
        with contextlib.suppress(BrowserError):
            await self.send("Fetch.enable", {"patterns": [{"urlPattern": "*"}]}, session=sid)
            await self.send("Target.setAutoAttach", {"autoAttach": True, "waitForDebuggerOnStart": True,
                                                     "flatten": True}, session=sid)
        with contextlib.suppress(BrowserError):
            await self.send("Runtime.runIfWaitingForDebugger", session=sid)

    async def send(self, method, params=None, session=True, timeout=30):
        if self.ws is None:
            raise BrowserError("The browser is not running")
        self.next_id += 1
        mid = self.next_id
        msg = {"id": mid, "method": method, "params": params or {}}
        if isinstance(session, str):
            msg["sessionId"] = session
        elif session and self.sid:
            msg["sessionId"] = self.sid
        fut = asyncio.get_running_loop().create_future()
        self.pending[mid] = fut
        await self.ws.send(json.dumps(msg))
        try:
            res = await asyncio.wait_for(fut, timeout)
        except asyncio.TimeoutError:
            self.pending.pop(mid, None)
            raise BrowserError(f"The browser did not answer ({method})")
        if "error" in res:
            raise BrowserError(str(res["error"].get("message") or res["error"])[:200])
        return res.get("result") or {}

    async def js(self, expr, timeout=20):
        r = await self.send("Runtime.evaluate", {"expression": expr, "returnByValue": True, "awaitPromise": True},
                            timeout=timeout)
        if r.get("exceptionDetails"):
            raise BrowserError("The page script failed: " + str(r["exceptionDetails"].get("text"))[:150])
        return (r.get("result") or {}).get("value")

    async def settle(self):
        deadline = time.monotonic() + LOAD_WAIT
        await asyncio.sleep(0.4)
        while time.monotonic() < deadline:
            with contextlib.suppress(BrowserError):
                if await self.js("document.readyState", timeout=5) == "complete":
                    break
            await asyncio.sleep(0.3)
        await asyncio.sleep(0.6)            # let scripts draw the page

    async def navigate(self, url):
        if not url_allowed(url):
            raise BrowserError("Only public http(s) pages can be opened (no localhost, LAN, file:// or chrome://)")
        self.blocked = []
        r = await self.send("Page.navigate", {"url": url})
        if r.get("errorText"):
            raise BrowserError(f"Could not open the page: {r['errorText']}")
        await self.settle()

    async def snapshot(self):
        data = json.loads(await self.js(SNAPSHOT_JS) or "{}")
        lines = [f"Page: {data.get('title') or '(no title)'}", f"URL: {data.get('url')}",
                 f"Scrolled {data.get('scroll', 0)} of {data.get('height', 0)} px", ""]
        lines.append(data.get("text") or "(no text)")
        if data.get("more"):
            lines.append("[… more text below: use browse(action=scroll)]")
        els = data.get("elements") or []
        if els:
            lines += ["", "Things you can use (number = n):"]
            for e in els:
                bits = [f"[{e['n']}] {e['tag']}"]
                if e.get("type"):
                    bits.append(f"type={e['type']}")
                if e.get("label"):
                    bits.append(f"“{e['label']}”")
                if e.get("href"):
                    bits.append(f"→ {e['href']}")
                if e.get("value"):
                    bits.append(f"value=“{e['value']}”")
                if e.get("options"):
                    bits.append("options: " + " | ".join(e["options"]))
                if e.get("offscreen"):
                    bits.append("(off screen)")
                lines.append(" ".join(bits))
        if self.blocked:
            lines += ["", "Blocked (not public): " + ", ".join(self.blocked[:5])]
        return "\n".join(lines)

    async def element(self, n):
        try:
            n = int(n)
        except (TypeError, ValueError):
            raise BrowserError("n must be the number of an element from the last read")
        info = await self.js(
            "(() => { const el = document.querySelector('[data-laios-n=\"%d\"]'); if (!el) return null;"
            " el.scrollIntoView({block: 'center'}); const r = el.getBoundingClientRect();"
            " return {x: r.left + r.width / 2, y: r.top + r.height / 2, tag: el.tagName.toLowerCase(),"
            " href: el.href || null, type: el.type || null}; })()" % n)
        if not info:
            raise BrowserError(f"There is no element [{n}] on the page now: read the page again")
        return info

    async def click_at(self, x, y):
        for kind in ("mouseMoved", "mousePressed", "mouseReleased"):
            await self.send("Input.dispatchMouseEvent", {"type": kind, "x": x, "y": y, "button": "left",
                                                         "clickCount": 1 if kind != "mouseMoved" else 0})

    async def key(self, name):
        if name not in KEYS:
            raise BrowserError("Key must be one of: " + ", ".join(KEYS))
        code, text = KEYS[name]
        base = {"key": " " if name == "Space" else name, "code": name, "windowsVirtualKeyCode": code}
        await self.send("Input.dispatchKeyEvent", {"type": "keyDown", **base, **({"text": text} if text else {})})
        await self.send("Input.dispatchKeyEvent", {"type": "keyUp", **base})

    async def close(self):
        if self.reader:
            self.reader.cancel()
        for job in list(self.jobs):
            job.cancel()
        if self.cm is not None:
            with contextlib.suppress(Exception):
                await self.cm.__aexit__(None, None, None)
        self.ws = None
        if self.cleanup:
            with contextlib.suppress(Exception):
                await self.cleanup()
            self.cleanup = None


async def session_for(key):
    async with _lock:
        s = _sessions.get(key)
        if s and s.ws is not None:
            s.used = time.monotonic()
            return s
        while len(_sessions) >= MAX_SESSIONS:             # close the longest idle one
            old = min(_sessions.values(), key=lambda x: x.used)
            _sessions.pop(old.key, None)
            await old.close()
        s = Session(key)
        await s.start()
        _sessions[key] = s
        return s


async def close(key):
    s = _sessions.pop(key, None)
    if s:
        await s.close()


async def close_all():
    for key in list(_sessions):
        await close(key)


async def reap():
    now = time.monotonic()
    for key, s in list(_sessions.items()):
        if now - s.used > IDLE_SECONDS:
            await close(key)


# ---- the two agent tools ----------------------------------------------------------------------

READ_ACTIONS = ("open", "read", "follow", "scroll", "back", "screenshot")
ACT_ACTIONS = ("click", "type", "press", "select")


def check(tool, args):
    action = str(args.get("action") or "")
    allowed = READ_ACTIONS if tool == "browse" else ACT_ACTIONS
    if action not in allowed:
        raise BrowserError(f"action must be one of: {', '.join(allowed)}")
    if action == "open" and not str(args.get("url") or "").strip():
        raise BrowserError("Missing argument: url")
    if action in ("follow", "click", "type", "select") and args.get("n") in (None, ""):
        raise BrowserError("Missing argument: n (the element number from the last read)")
    if action in ("type", "select") and args.get("text") is None:
        raise BrowserError("Missing argument: text")
    if action == "press" and str(args.get("key") or "") not in KEYS:
        raise BrowserError("key must be one of: " + ", ".join(KEYS))


async def run(tool, args, key, workspace):
    check(tool, args)
    action = args["action"]
    await reap()
    if action != "open" and key not in _sessions:
        raise BrowserError("No page is open yet: use browse(action=open, url=...) first")
    s = await session_for(key)

    if action == "open":
        url = str(args["url"]).strip()
        if "://" not in url and not url.startswith(("data:", "about:")):
            url = "https://" + url
        await s.navigate(url)
    elif action == "follow":
        el = await s.element(args["n"])
        if el["tag"] != "a" or not el.get("href") or not str(el["href"]).startswith(("http://", "https://")):
            raise BrowserError("follow only opens links (a elements with a web address). "
                               "Buttons and forms need browser_act(action=click).")
        await s.navigate(el["href"])
    elif action == "scroll":
        down = str(args.get("direction") or "down").lower() != "up"
        await s.js(f"window.scrollBy(0, {'' if down else '-'}Math.round(innerHeight * 0.85))")
        await asyncio.sleep(0.5)
    elif action == "back":
        await s.js("history.back()")
        await s.settle()
    elif action == "screenshot":
        shot = await s.send("Page.captureScreenshot", {"format": "png"})
        s.shots += 1
        folder = Path(workspace) / "browser"
        folder.mkdir(parents=True, exist_ok=True)
        name = f"screenshot-{time.strftime('%Y%m%d-%H%M%S')}-{s.shots}.png"
        (folder / name).write_bytes(base64.b64decode(shot.get("data") or ""))
        return f"Saved a screenshot of the page to browser/{name} in your workspace.\n\n" + await s.snapshot()
    elif action == "click":
        el = await s.element(args["n"])
        await s.click_at(el["x"], el["y"])
        await s.settle()
    elif action == "type":
        el = await s.element(args["n"])
        if el["tag"] not in ("input", "textarea") and el["tag"] != "div":
            raise BrowserError("type works on text fields (input, textarea)")
        await s.click_at(el["x"], el["y"])
        await s.js("(() => { const el = document.querySelector('[data-laios-n=\"%d\"]');"
                   " if (el && 'select' in el) el.select(); })()" % int(args["n"]))
        await s.send("Input.insertText", {"text": str(args["text"])[:2000]})
        if str(args.get("submit") or "").lower() in ("true", "1", "yes"):
            await s.key("Enter")
            await s.settle()
        else:
            await asyncio.sleep(0.4)
    elif action == "press":
        await s.key(str(args["key"]))
        await s.settle()
    elif action == "select":
        el = await s.element(args["n"])
        if el["tag"] != "select":
            raise BrowserError("select works on drop-down lists only")
        ok = await s.js("(() => { const el = document.querySelector('[data-laios-n=\"%d\"]'); const want = %s.toLowerCase();"
                        " const o = Array.from(el.options).find(o => o.text.trim().toLowerCase() === want || o.value.toLowerCase() === want);"
                        " if (!o) return false; el.value = o.value; el.dispatchEvent(new Event('input', {bubbles: true}));"
                        " el.dispatchEvent(new Event('change', {bubbles: true})); return true; })()"
                        % (int(args["n"]), json.dumps(str(args["text"]))))
        if not ok:
            raise BrowserError("That option is not in the list")
        await asyncio.sleep(0.4)
    return await s.snapshot()
