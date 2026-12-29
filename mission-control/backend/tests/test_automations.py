"""Automations: When -> Only if -> Do (conditions, folder, schedule, feeds, failures, API, webhook)."""
import asyncio
import time
from datetime import datetime, timedelta, timezone

from fastapi import FastAPI
from fastapi.testclient import TestClient

from tests.test_gateway_persistence import HEADERS
from app.services import automations as au


def make(**kw):
    a = {"id": kw.pop("id", "a1"), "name": "Test", "enabled": True, "when": {"type": "manual"},
         "only_if": [], "do": [{"type": "notify", "title": "Hi {{event.name}}", "body": "{{result}}"}],
         "created_at": au.iso(), "state": {}, "token": "secret-token"}
    a.update(kw)
    au.put(a)
    return a


def test_conditions():
    at = datetime(2026, 12, 18, 10, 30, tzinfo=timezone.utc)   # Friday
    a = make(only_if=[{"type": "time", "from": "09:00", "to": "17:00", "days": [1, 2, 3, 4, 5], "timezone": "UTC"}])
    assert au.check_conditions(a, {}, at) is None
    assert "outside" in au.check_conditions(a, {}, at.replace(hour=20))
    assert "days" in au.check_conditions(a, {}, at + timedelta(days=1))
    a = make(only_if=[{"type": "contains", "text": "cisco, juniper"}])
    assert au.check_conditions(a, {"title": "New Juniper advisory"}) is None
    assert au.check_conditions(a, {"title": "Weather"}) is not None
    a = make(only_if=[{"type": "not_contains", "text": "test"}])
    assert au.check_conditions(a, {"title": "a test run"}) is not None
    a = make(only_if=[{"type": "cooldown", "minutes": 30}], state={"last_done": au.iso(at - timedelta(minutes=10))})
    assert "30 min" in au.check_conditions(a, {}, at)
    assert au.check_conditions(a, {}, at + timedelta(minutes=25)) is None


def test_folder_fires_once_file_stopped_changing(tmp_path):
    folder = tmp_path / "inbox"
    folder.mkdir()
    (folder / "old.txt").write_text("already here")
    a = make(when={"type": "folder", "path": str(folder), "pattern": "*.txt", "on": "created"})
    assert au.check_folder(a) == []                  # first look only remembers
    f = folder / "new.txt"
    f.write_text("part one")
    (folder / "skip.pdf").write_text("x")
    (folder / "x.txt.download").write_text("x")
    assert au.check_folder(a) == []                  # seen, waits one more check
    f.write_text("part one and two")                 # still being written
    assert au.check_folder(a) == []
    ev = au.check_folder(a)
    assert [e["name"] for e in ev] == ["new.txt"] and ev[0]["text"] == "part one and two"
    assert au.check_folder(a) == []                  # fires once
    (folder / "old.txt").write_text("changed")       # modified is not "created"
    au.check_folder(a)
    assert au.check_folder(a) == []


def test_folder_must_not_be_protected():
    import pytest
    from pathlib import Path
    with pytest.raises(ValueError):
        au.folder_path(str(Path.home()))
    with pytest.raises(ValueError):
        au.folder_path("relative/path")


def test_schedule_catch_up_and_missed():
    a = make(when={"type": "schedule", "cron": "0 8 * * *", "timezone": "UTC", "catch_up": True})
    at = datetime(2026, 12, 18, 7, 0, tzinfo=timezone.utc)
    assert au.check_schedule(a, at) == []
    a = au.get("a1")
    assert a["state"]["next_run"].startswith("2026-12-18T08:00")
    assert au.check_schedule(a, at.replace(hour=8, minute=0, second=10))[0]["title"] == "Scheduled run"
    a = au.get("a1")
    # the Mac slept through the next one: catch up once
    ev = au.check_schedule(a, datetime(2026, 12, 19, 13, 0, tzinfo=timezone.utc))
    assert ev and ev[0]["missed"] is True
    a = au.get("a1")
    a["when"]["catch_up"] = False
    au.put(a)
    assert au.check_schedule(a, datetime(2026, 12, 21, 13, 0, tzinfo=timezone.utc)) == []
    assert au.runs("a1")[0]["status"] == "missed"


FEED = """<?xml version="1.0"?><rss><channel>
<item><title>Cisco fixes a bug</title><link>https://x/1</link><guid>1</guid><description>&lt;p&gt;Patch now&lt;/p&gt;</description></item>
<item><title>Other</title><link>https://x/2</link><guid>2</guid></item></channel></rss>"""
ATOM = """<feed xmlns="http://www.w3.org/2005/Atom"><entry><title>Atom one</title><id>a1</id>
<link href="https://y/1"/><summary>Short</summary></entry></feed>"""


def test_parse_feeds():
    items = au.parse_feed(FEED)
    assert items[0] == {"title": "Cisco fixes a bug", "link": "https://x/1", "id": "1", "summary": "Patch now"}
    assert au.parse_feed(ATOM)[0]["link"] == "https://y/1"
    import pytest
    with pytest.raises(ValueError):
        au.parse_feed('<?xml version="1.0"?><!DOCTYPE r [<!ENTITY a "x">]><r>&a;</r>')


def test_rss_new_items_only(monkeypatch):
    import httpx
    body = {"text": FEED}
    real = httpx.AsyncClient

    def client(**kw):
        kw["transport"] = httpx.MockTransport(lambda req: httpx.Response(200, text=body["text"]))
        return real(**kw)
    monkeypatch.setattr(au.httpx, "AsyncClient", client)
    a = make(when={"type": "rss", "url": "https://feed.example/rss", "minutes": 5})
    at = datetime(2026, 12, 18, 10, 0, tzinfo=timezone.utc)
    assert asyncio.run(au.check_rss(a, at)) == []            # first look seeds
    body["text"] = FEED.replace("<channel>", "<channel><item><title>New one</title><guid>3</guid></item>")
    assert asyncio.run(au.check_rss(au.get("a1"), at + timedelta(minutes=1))) == []   # too soon
    ev = asyncio.run(au.check_rss(au.get("a1"), at + timedelta(minutes=6)))
    assert [e["title"] for e in ev] == ["New one"]
    assert asyncio.run(au.check_rss(au.get("a1"), at + timedelta(minutes=12))) == []


def test_failures_become_events(monkeypatch):
    sent = []
    monkeypatch.setattr("app.workflows.notify.notify", lambda *a, **k: sent.append(a))
    au.on_notification("Workflow failed: backup", "disk full", "error", "workflow")
    au.on_notification("Automation failed: x", "loop", "error", "automation")   # never loops
    au.on_notification("All good", "", "info", "workflow")
    make(when={"type": "failed", "source": "workflows"}, only_if=[{"type": "contains", "text": "backup"}],
         do=[{"type": "notify", "title": "Why: {{event.title}}", "body": "{{event.error}}"}])

    async def go():
        await au.tick()
        await asyncio.sleep(0.1)
    asyncio.run(go())
    assert sent and sent[0][0] == "Why: Workflow failed: backup" and sent[0][1] == "disk full"
    assert au._pending_failures == []
    assert au.runs("a1")[0]["status"] == "done"


def test_ask_ai_result_flows_to_next_step(monkeypatch):
    sent, seen = [], {}
    monkeypatch.setattr("app.workflows.notify.notify", lambda *a, **k: sent.append(a))

    async def complete(agent, msgs, ctx=None):
        seen["provider"], seen["prompt"] = agent["provider"], msgs[-1]["content"]
        return "<think>hm</think>Three bullets", {}, 0
    monkeypatch.setattr("app.agents.llm.complete", complete)
    monkeypatch.setattr("app.agents.llm.local_default", lambda: "local-mlx")
    a = make(do=[{"type": "ask_ai", "prompt": "Summarize {{event.name}}"},
                 {"type": "notify", "title": "Done {{event.name}}", "body": "{{result}}"}])
    run = asyncio.run(au.execute(a, {"name": "notes.txt"}, "manual"))
    assert run["status"] == "done" and seen == {"provider": "local-mlx", "prompt": "Summarize notes.txt"}
    assert sent[0][:2] == ("Done notes.txt", "Three bullets")


def test_failed_step_is_recorded_and_notified(monkeypatch):
    sent = []
    monkeypatch.setattr("app.workflows.notify.notify", lambda *a, **k: sent.append(a))
    a = make(do=[{"type": "agent", "agent_id": "nobody", "prompt": "x"}])
    run = asyncio.run(au.execute(a, {}, "manual"))
    assert run["status"] == "failed" and "agent not found" in run["steps"][0]["error"]
    assert sent[0][0] == "Automation failed: Test" and sent[0][3] == "automation"


def api():
    app = FastAPI()
    app.include_router(au.router)
    return TestClient(app, base_url="http://127.0.0.1:8090", client=("127.0.0.1", 5000))


def test_api_and_webhook(monkeypatch):
    sent = []
    monkeypatch.setattr("app.workflows.notify.notify", lambda *a, **k: sent.append(a))
    c = api()
    r = c.post("/api/v1/automations", headers=HEADERS, json={"name": "x", "when": {"type": "rss", "url": "ftp://x"},
                                                             "do": [{"type": "notify"}]})
    assert r.status_code == 422 and "http" in r.json()["detail"]
    r = c.post("/api/v1/automations", headers=HEADERS, json={
        "name": "Hook", "when": {"type": "webhook"},
        "only_if": [{"type": "contains", "text": "deploy"}],
        "do": [{"type": "notify", "title": "Got {{event.data.service}}", "body": "{{event.body}}"}]})
    assert r.status_code == 201
    a = r.json()
    assert "token" not in a and a["webhook_path"].startswith("/api/v1/automations/hook/")
    assert c.get("/api/v1/automations").status_code == 401
    listing = c.get("/api/v1/automations", headers=HEADERS).json()
    assert listing["automations"][0]["id"] == a["id"] and listing["templates"]
    bad = a["webhook_path"].rsplit("/", 1)[0] + "/wrong"
    assert c.post(bad, json={}).status_code == 404
    assert c.post(a["webhook_path"], json={"service": "web", "msg": "hello"}).json() == {
        "status": "skipped", "reason": "text does not contain 'deploy'"}
    assert c.post(a["webhook_path"], json={"service": "web", "msg": "deploy done"}).json()["status"] == "started"
    for _ in range(50):
        if sent:
            break
        time.sleep(0.05)
    assert sent[0][0] == "Got web"
    runs = c.get(f"/api/v1/automations/{a['id']}/runs", headers=HEADERS).json()["runs"]
    assert [r["status"] for r in runs][-1] == "skipped"
    old = a["webhook_path"]
    new = c.post(f"/api/v1/automations/{a['id']}/token", headers=HEADERS).json()["webhook_path"]
    assert new != old and c.post(old, json={}).status_code == 404
    assert c.delete(f"/api/v1/automations/{a['id']}", headers=HEADERS).status_code == 204
    assert c.get("/api/v1/automations", headers=HEADERS).json()["automations"] == []


def test_templates_are_valid():
    for t in au.TEMPLATES:
        if t["when"]["type"] == "folder":
            continue   # ~/Downloads may not exist on a test machine
        au.validate(t)
