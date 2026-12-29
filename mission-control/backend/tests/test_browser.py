"""Agent browser: URL guard, tool arguments, approvals, and a real headless Chrome run."""
import asyncio
import urllib.parse
from pathlib import Path

import pytest

from app.agents import autoapprove, browser, tools


def test_url_guard(monkeypatch):
    monkeypatch.setattr(browser, "resolve", lambda host: {"example.com": ["93.184.215.14"],
                                                          "evil.example": ["10.0.0.5"]}.get(host, []))
    browser._host_ok.clear()
    assert browser.url_allowed("https://example.com/a")
    for bad in ("http://localhost:8090/", "http://127.0.0.1/", "http://192.168.1.1/", "file:///etc/passwd",
                "chrome://settings", "http://evil.example/", "http://printer.local/", "ftp://example.com/",
                "http://[::1]/", "about:config"):
        assert not browser.url_allowed(bad), bad
    assert browser.url_allowed("data:text/html,hi") and browser.url_allowed("about:blank")


def test_arguments_and_approvals():
    with pytest.raises(tools.ToolError):
        tools.check_args("browse", {"action": "click", "n": 1})          # clicking is browser_act
    with pytest.raises(tools.ToolError):
        tools.check_args("browse", {"action": "open"})
    with pytest.raises(tools.ToolError):
        tools.check_args("browser_act", {"action": "type", "n": 2})
    tools.check_args("browser_act", {"action": "press", "key": "Enter"})
    agent = {"id": "research", "approval_mode": "dangerous"}
    assert not tools.needs_approval(agent, "browse", {"action": "open", "url": "https://example.com"})
    assert tools.needs_approval(agent, "browser_act", {"action": "click", "n": 1})
    assert tools.needs_approval({**agent, "approval_mode": "none"}, "browser_act", {"action": "click", "n": 1})
    assert autoapprove.decide(agent, "browse", {}, "/tmp")[0] is True
    assert autoapprove.decide(agent, "browser_act", {}, "/tmp")[0] is False


PAGE = """<html><head><title>Shop test</title></head><body>
<h1>Find a product</h1>
<input id="q" placeholder="Search products">
<select id="size"><option>Small</option><option>Large</option></select>
<button id="go" onclick="document.getElementById('out').innerText = 'Results for ' + document.getElementById('q').value + ' / ' + document.getElementById('size').value">Search</button>
<p id="out">nothing yet</p>
<img src="http://127.0.0.1:9/tracker.png">
<script>document.body.insertAdjacentHTML('beforeend', '<p>Built by JavaScript</p>')</script>
</body></html>"""


@pytest.mark.skipif(not browser.find_browser(), reason="no Chrome on this machine")
def test_real_browser(tmp_path):
    url = "data:text/html," + urllib.parse.quote(PAGE)
    key = "test:" + str(tmp_path)

    async def go():
        try:
            out = await browser.run("browse", {"action": "open", "url": url}, key, str(tmp_path))
            assert "Page: Shop test" in out and "Built by JavaScript" in out
            assert "Blocked (not public): http://127.0.0.1:9/tracker.png" in out
            lines = {ln.split("]")[0].strip("["): ln for ln in out.splitlines() if ln.startswith("[")}
            field = next(k for k, v in lines.items() if "Search products" in v)
            pick = next(k for k, v in lines.items() if "select" in v)
            button = next(k for k, v in lines.items() if "button" in v)
            await browser.run("browser_act", {"action": "type", "n": field, "text": "lamp"}, key, str(tmp_path))
            await browser.run("browser_act", {"action": "select", "n": pick, "text": "large"}, key, str(tmp_path))
            out = await browser.run("browser_act", {"action": "click", "n": button}, key, str(tmp_path))
            assert "Results for lamp / Large" in out
            out = await browser.run("browse", {"action": "screenshot"}, key, str(tmp_path))
            shots = list((tmp_path / "browser").glob("*.png"))
            assert shots and shots[0].read_bytes()[:4] == b"\x89PNG"
            with pytest.raises(browser.BrowserError):
                await browser.run("browse", {"action": "open", "url": "http://127.0.0.1:8090/"}, key, str(tmp_path))
            with pytest.raises(browser.BrowserError):
                await browser.run("browse", {"action": "follow", "n": button}, key, str(tmp_path))
        finally:
            await browser.close_all()
        assert not browser._sessions
    asyncio.run(go())


def test_no_page_yet(tmp_path):
    with pytest.raises(browser.BrowserError, match="No page is open"):
        asyncio.run(browser.run("browse", {"action": "read"}, "none:" + str(tmp_path), str(tmp_path)))


def test_macos_browser_starts_as_its_own_app(monkeypatch, tmp_path):
    from app.agents import browser as br
    monkeypatch.setattr(br.sys, "platform", "darwin")
    monkeypatch.delenv("LOCAL_AI_BROWSER_DIRECT", raising=False)
    exe = "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"
    if br.Path("/usr/bin/open").exists():
        assert br.app_bundle(exe) == "/Applications/Google Chrome.app"
    assert br.app_bundle("/opt/homebrew/bin/chromium") is None
    monkeypatch.setenv("LOCAL_AI_BROWSER_DIRECT", "1")
    assert br.app_bundle(exe) is None
    monkeypatch.setattr(br.sys, "platform", "linux")
    monkeypatch.delenv("LOCAL_AI_BROWSER_DIRECT")
    assert br.app_bundle(exe) is None


def test_an_open_command_that_never_returns_does_not_block(monkeypatch, tmp_path):
    """macOS: the browser runs, only `open` hangs."""
    killed = []

    class Hanging:
        returncode = None

        async def wait(self):
            await asyncio.sleep(60)

        def kill(self):
            killed.append(1)

    async def start(*argv, **kw):
        profile = next(a for a in argv if a.startswith("--user-data-dir=")).split("=", 1)[1]
        (Path(profile) / "DevToolsActivePort").write_text("4321\n/devtools/browser/x")
        return Hanging()
    monkeypatch.setattr(browser, "find_browser", lambda: "/Applications/X.app/Contents/MacOS/X")
    monkeypatch.setattr(browser, "app_bundle", lambda exe: "/Applications/X.app")
    monkeypatch.setattr(browser, "OPEN_WAIT", 0.05)
    monkeypatch.setattr(browser.asyncio, "create_subprocess_exec", start)

    async def go():
        url, cleanup = await browser._launch()
        await cleanup()
        return url
    assert asyncio.run(go()) == "ws://127.0.0.1:4321/devtools/browser/x" and killed
