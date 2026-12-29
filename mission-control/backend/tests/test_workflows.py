"""Phase 6 (167): workflow engine, branching, parallelism, approvals,
retries, scheduler, versions, templates, notifications."""
import time
from datetime import datetime, timezone

import pytest

from tests.test_gateway_persistence import HEADERS, client, fake  # noqa: F401
from app.agents import store as astore, tools as atools
from app.services import audit_log
from app.workflows import api, cron, engine as eng, notify, store

WS = "/api/v1/workflows"


@pytest.fixture
def wf(client, tmp_path, monkeypatch):  # noqa: F811
    monkeypatch.setattr(store, "DB_PATH", tmp_path / "workflows.sqlite3")
    monkeypatch.setattr(astore, "DB_PATH", tmp_path / "agents.sqlite3")
    monkeypatch.setattr(atools, "DATA_DIR", tmp_path)
    monkeypatch.setattr(audit_log, "AUDIT_FILE", tmp_path / "audit.jsonl")
    monkeypatch.setattr(notify, "SETTINGS_FILE", tmp_path / "ns.json")
    monkeypatch.setattr(notify, "macos_banner", lambda *a: None)
    monkeypatch.setenv("LOCAL_AI_AGENT_SANDBOX", "off")
    engine = eng.Engine()
    monkeypatch.setattr(eng, "engine", engine)
    monkeypatch.setattr(api, "engine", engine)
    client.app.include_router(api.router)
    client.app.include_router(notify.make_router())
    yield client, engine
    store.close()
    astore.close()


def node(id, type, **config):
    extra = config.pop("_", {})
    return {"id": id, "type": type, "name": id, "config": config, **extra}


def create(c, nodes, edges, name="Test"):
    r = c.post(WS, headers=HEADERS, json={"name": name, "definition": {"nodes": nodes, "edges": edges}})
    assert r.status_code == 201, r.text
    return r.json()["id"]


def run_and_wait(c, wid, inp=None, until=("completed", "failed", "cancelled")):
    rid = c.post(f"{WS}/{wid}/run", headers=HEADERS, json={"input": inp or {}}).json()["run_id"]
    return rid, wait(c, rid, until)


def wait(c, rid, until=("completed", "failed", "cancelled"), timeout=10):
    end = time.time() + timeout
    while time.time() < end:
        r = c.get(f"{WS}/runs/{rid}", headers=HEADERS).json()
        if r["status"] in until:
            return r
        time.sleep(0.05)
    raise AssertionError(f"run stuck: {r['status']} {r['nodes']}")


def test_cron():
    t = datetime(2026, 12, 16, 7, 59, tzinfo=timezone.utc)
    assert cron.next_time("0 8 * * *", t, "UTC").hour == 8
    w = cron.next_time("0 8 * * *", t, "Europe/Warsaw")
    assert w.hour == 8 and w.utcoffset().total_seconds() == 3600
    assert cron.next_time("*/15 * * * *", t).minute == 0
    fri = datetime(2026, 12, 18, 9, 0, tzinfo=timezone.utc)  # Friday
    assert cron.next_time("30 7 * * 1-5", fri).weekday() == 0  # Monday
    with pytest.raises(cron.CronError):
        cron.parse("61 * * * *")


def test_validation(wf):
    c, _ = wf
    bad = {"name": "x", "definition": {"nodes": [node("a", "set"), node("b", "set")],
                                       "edges": [{"from": "a", "to": "b"}, {"from": "b", "to": "a"}]}}
    assert "loop" in c.post(WS, headers=HEADERS, json=bad).json()["detail"]
    bad["definition"] = {"nodes": [node("a", "nope")], "edges": []}
    assert c.post(WS, headers=HEADERS, json=bad).status_code == 422


def test_branching_templating_parallel(wf):
    c, _ = wf
    wid = create(c, [
        node("start", "trigger"),
        node("vars", "set", vars={"who": "{{input.name}}"}),
        node("check", "condition", left="{{vars.who}}", op="equals", right="Marek"),
        node("yes", "delay", seconds=0.3),
        node("yes2", "delay", seconds=0.3),
        node("no", "notify", title="no"),
        node("end", "notify", title="hello {{vars.who}}"),
    ], [
        {"from": "start", "to": "vars"}, {"from": "vars", "to": "check"},
        {"from": "check", "to": "yes", "condition": "true"},
        {"from": "check", "to": "yes2", "condition": "true"},
        {"from": "check", "to": "no", "condition": "false"},
        {"from": "yes", "to": "end"}, {"from": "yes2", "to": "end"},
    ])
    t0 = time.time()
    _, r = run_and_wait(c, wid, {"name": "Marek"})
    assert r["status"] == "completed", r
    assert time.time() - t0 < 0.55  # the two delays ran in parallel
    n = r["nodes"]
    assert n["no"]["status"] == "skipped" and n["end"]["status"] == "completed"
    notes = c.get("/api/v1/notifications", headers=HEADERS).json()
    assert notes["notifications"][0]["title"] == "hello Marek" and notes["unread"] == 1


def test_retry_error_branch_and_failure(wf, monkeypatch):
    c, _ = wf
    calls = {"n": 0}
    orig = eng.Engine.run_node

    async def flaky(self, run_id, nd, ctx):
        if nd["id"] == "flaky":
            calls["n"] += 1
            if calls["n"] < 3:
                raise eng.NodeError("boom")
            return {"text": "ok"}
        return await orig(self, run_id, nd, ctx)
    monkeypatch.setattr(eng.Engine, "run_node", flaky)
    wid = create(c, [node("flaky", "set", _={"retry": {"max": 3, "delay": 0}})], [])
    _, r = run_and_wait(c, wid)
    assert r["status"] == "completed" and r["nodes"]["flaky"]["attempt"] == 3

    wid = create(c, [node("bad", "condition", left="x", op="gt", right="1"),
                     node("alert", "notify", title="failed: {{nodes.bad.error}}")],
                 [{"from": "bad", "to": "alert", "condition": "error"}], name="E")
    _, r = run_and_wait(c, wid)
    assert r["status"] == "completed" and r["nodes"]["alert"]["status"] == "completed"

    wid = create(c, [node("bad", "condition", left="x", op="gt", right="1"),
                     node("after", "notify", title="x")],
                 [{"from": "bad", "to": "after"}], name="F")
    _, r = run_and_wait(c, wid)
    assert r["status"] == "failed" and r["nodes"]["after"]["status"] == "skipped"


def test_shell_node(wf):
    c, _ = wf
    wid = create(c, [node("sh", "shell", command="echo hi {{input.x}}"),
                     node("check", "condition", left="{{nodes.sh.output}}", op="contains", right="hi 5")],
                 [{"from": "sh", "to": "check"}])
    _, r = run_and_wait(c, wid, {"x": 5})
    assert r["status"] == "completed" and r["nodes"]["check"]["output"]["result"] is True


def test_approval_node_waits_and_resumes(wf):
    c, _ = wf
    wid = create(c, [node("ask", "approval", title="Deploy?"), node("go", "notify", title="deployed")],
                 [{"from": "ask", "to": "go"}])
    rid, r = run_and_wait(c, wid, until=("waiting",))
    ap = c.get(f"{WS}/approvals", headers=HEADERS).json()["approvals"]
    assert ap[0]["title"] == "Deploy?"
    c.post(f"{WS}/approvals/{ap[0]['id']}", headers=HEADERS, json={"decision": "approve"})
    r = wait(c, rid)
    assert r["status"] == "completed" and r["nodes"]["go"]["status"] == "completed"

    rid, _ = run_and_wait(c, wid, until=("waiting",))
    ap = c.get(f"{WS}/approvals", headers=HEADERS).json()["approvals"]
    c.post(f"{WS}/approvals/{ap[0]['id']}", headers=HEADERS, json={"decision": "reject", "note": "no"})
    r = wait(c, rid)
    assert r["status"] == "failed" and "rejected" in r["nodes"]["ask"]["error"]


def test_agent_node(wf, monkeypatch):
    c, _ = wf
    from app.agents import runtime as rt
    rt.seed_defaults()
    wid = create(c, [node("a", "agent", agent_id="research", prompt="Summarize {{input.topic}}"),
                     node("n", "notify", title="{{nodes.a.output}}")], [{"from": "a", "to": "n"}])
    rid = c.post(f"{WS}/{wid}/run", headers=HEADERS, json={"input": {"topic": "BGP"}}).json()["run_id"]
    for _ in range(100):
        tasks = astore.list_tasks(tag=f"workflow:{wid}")
        if tasks:
            break
        time.sleep(0.05)
    assert tasks[0]["input"] == "Summarize BGP"
    astore.set_task(tasks[0]["id"], status="completed", result="BGP summary")
    r = wait(c, rid)
    assert r["status"] == "completed"
    assert c.get("/api/v1/notifications", headers=HEADERS).json()["notifications"][0]["title"] == "BGP summary"


def test_cancel_run(wf):
    c, _ = wf
    wid = create(c, [node("d", "delay", seconds=30)], [])
    rid = c.post(f"{WS}/{wid}/run", headers=HEADERS, json={}).json()["run_id"]
    time.sleep(0.1)
    assert c.post(f"{WS}/runs/{rid}/cancel", headers=HEADERS).json()["status"] == "cancelled"


def test_versions_templates_and_schedule(wf):
    c, engine = wf
    r = c.post(f"{WS}/from-template", headers=HEADERS, json={"template": "daily-security-review"})
    assert r.status_code == 201, r.text
    w = r.json()
    assert w["enabled"] is False and w["schedule"] == "0 8 * * *" and w["next_run"] is None
    wid = w["id"]
    body = {"name": w["name"], "description": "", "enabled": True, "definition": w["definition"]}
    w2 = c.put(f"{WS}/{wid}", headers=HEADERS, json=body).json()
    assert w2["next_run"] and w2["version"] == 1
    body["definition"]["nodes"][0]["config"]["schedule"] = "0 9 * * *"
    assert c.put(f"{WS}/{wid}", headers=HEADERS, json=body).json()["version"] == 2
    assert c.post(f"{WS}/{wid}/versions/1/restore", headers=HEADERS).json()["version"] == 3
    assert c.get(f"{WS}/{wid}", headers=HEADERS).json()["schedule"] == "0 8 * * *"
    # scheduler fires when due
    store.update("workflows", {"id": wid}, {"next_run": "2000-01-01T00:00:00+00:00"})
    async def tick():
        return engine.tick()
    fired = c.portal.call(tick)
    assert len(fired) == 1
    assert store.q1("SELECT next_run FROM workflows WHERE id=?", (wid,))["next_run"] > "2026"
    assert c.post(f"{WS}/cron/preview", headers=HEADERS,
                  json={"schedule": "bad", "timezone": "UTC"}).status_code == 422


def test_notifications_to_slack_and_email(wf, monkeypatch, tmp_path):
    from app.integrations import apps
    from app.services import vault
    c, _ = wf
    monkeypatch.setenv("LOCAL_AI_VAULT_DIR", str(tmp_path / "vault"))
    monkeypatch.setattr(vault, "META_FILE", tmp_path / "vault.json")
    monkeypatch.setattr(apps, "FILE", tmp_path / "integrations.json")
    slack = apps.add("slack", "Alerts", {})
    vault.put_secret(apps.secret_name(slack["id"]), "https://hooks.slack.com/services/T/B/x")

    posted, mails = [], []

    class Resp:
        status_code = 200
    monkeypatch.setattr(notify.httpx, "post", lambda url, json, timeout: posted.append((url, json)) or Resp())

    class FakeSMTP:
        def __init__(self, host, port, timeout=None):
            self.host = host
        def __enter__(self):
            return self
        def __exit__(self, *a):
            return False
        def starttls(self, context=None):
            pass
        def login(self, user, pw):
            mails.append(("login", user, pw))
        def send_message(self, msg):
            mails.append(("send", msg["To"], msg["Subject"]))
    monkeypatch.setattr(notify.smtplib, "SMTP", FakeSMTP)
    monkeypatch.setattr(notify, "_spawn", lambda fn, *args: fn(*args))

    assert c.put("/api/v1/notifications/settings", headers=HEADERS, json={
        "macos": False, "approvals": True, "slack_app": "nope"}).status_code == 422
    r = c.put("/api/v1/notifications/settings", headers=HEADERS, json={
        "macos": False, "approvals": True, "slack_app": slack["id"], "min_level": "warning",
        "email": {"enabled": True, "host": "smtp.example.com", "port": 587, "security": "starttls",
                  "user": "me@example.com", "to": "me@example.com", "password": "app-pass"}})
    assert r.status_code == 200, r.text
    s = r.json()
    assert s["email"]["has_password"] is True and "app-pass" not in r.text

    notify.notify("just info", "x", "info")
    assert posted == [] and mails == []
    notify.notify("Disk almost full", "95% used", "warning")
    assert posted[0][1]["text"].startswith("⚠️ *Disk almost full*")
    assert ("login", "me@example.com", "app-pass") in mails
    assert ("send", "me@example.com", "[Mac Local AI OS] Disk almost full") in mails

    t = c.post("/api/v1/notifications/test", headers=HEADERS, json={"channel": "slack"}).json()
    assert t["ok"] is True
    monkeypatch.setattr(FakeSMTP, "login", lambda self, u, p: (_ for _ in ()).throw(OSError("bad login")))
    t = c.post("/api/v1/notifications/test", headers=HEADERS, json={"channel": "email"}).json()
    assert t["ok"] is False and "bad login" in t["error"]
