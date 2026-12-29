"""Phase 10 (171): version, databases, startup service, updates, config export/import,
readiness, plus whole-app integration and security checks."""
import json
import plistlib
import sqlite3
import subprocess

import pytest
from fastapi.testclient import TestClient

from tests.test_gateway_persistence import HEADERS, client, fake  # noqa: F401
from app.core import config
from app.system import config_io, database, launchagent, readiness, updates, version


@pytest.fixture
def data(tmp_path, monkeypatch):
    monkeypatch.setattr(database, "DATA_DIR", tmp_path)
    monkeypatch.setattr(database, "STATE_FILE", tmp_path / "system-state.json")
    monkeypatch.setattr(database, "SNAP_DIR", tmp_path / "upgrade-backups")
    return tmp_path


def make_db(path, rows=3):
    c = sqlite3.connect(path)
    c.execute("PRAGMA journal_mode=WAL")
    c.execute("CREATE TABLE t (id INTEGER PRIMARY KEY, v TEXT)")
    c.executemany("INSERT INTO t (v) VALUES (?)", [(f"row{i}",) for i in range(rows)])
    c.execute("PRAGMA user_version = 4")
    c.commit()
    c.close()


# ---- 171M version --------------------------------------------------------------------------

def test_version_file(tmp_path, monkeypatch):
    f = tmp_path / "VERSION"
    f.write_text("1.0.0\n")
    monkeypatch.setattr(version, "VERSION_FILE", f)
    assert version.current() == "1.0.0"
    f.unlink()
    assert version.current() == "0.0.0"


def test_repo_version_is_semver():
    v = (config.BASE_DIR / "VERSION").read_text().strip() if (config.BASE_DIR / "VERSION").exists() else "1.0.0"
    assert len(v.split(".")) == 3 and all(p.isdigit() for p in v.split("."))


# ---- 171H databases ------------------------------------------------------------------------

def test_first_start_records_version_without_copy(data, monkeypatch):
    make_db(data / "agents.sqlite3")
    monkeypatch.setattr(version, "current", lambda: "1.0.0")
    r = database.on_startup()
    assert r == {"from": None, "to": "1.0.0", "backup": None}
    assert database.on_startup() is None  # same version: nothing to do
    assert not (data / "upgrade-backups").exists()


def test_new_version_copies_every_database_first(data, monkeypatch):
    make_db(data / "agents.sqlite3", 5)
    make_db(data / "usage.sqlite3", 2)
    monkeypatch.setattr(version, "current", lambda: "1.0.0")
    database.on_startup()
    monkeypatch.setattr(version, "current", lambda: "1.1.0")
    r = database.on_startup()
    assert r["from"] == "1.0.0" and sorted(r["backup"]["databases"]) == ["agents.sqlite3", "usage.sqlite3"]
    copy = sqlite3.connect(f"{r['backup']['folder']}/agents.sqlite3")
    assert copy.execute("SELECT COUNT(*) FROM t").fetchone()[0] == 5  # WAL content included
    copy.close()
    st = database.status(check=True)
    assert st["upgrades"][0]["to"] == "1.1.0" and len(st["upgrade_backups"]) == 1
    agents = next(d for d in st["databases"] if d["file"] == "agents.sqlite3")
    assert agents["ok"] is True and agents["schema_version"] == 4 and agents["name"].startswith("Agents")


def test_snapshots_are_pruned(data):
    make_db(data / "a.sqlite3")
    for i in range(database.KEEP + 2):
        (data / "upgrade-backups" / f"2026010{i}-old").mkdir(parents=True)
    database.snapshot("manual")
    assert len(list((data / "upgrade-backups").iterdir())) == database.KEEP


def test_corrupt_database_is_reported(data):
    (data / "broken.sqlite3").write_bytes(b"SQLite format 3\x00" + b"\x00" * 200)
    st = database.status(check=True)
    assert st["databases"][0]["ok"] is False and st["databases"][0]["problem"]


# ---- 171B startup service ------------------------------------------------------------------

def test_launch_agent_plist(tmp_path, monkeypatch):
    monkeypatch.setattr(launchagent, "AGENTS_DIR", tmp_path / "LaunchAgents")
    monkeypatch.setattr(launchagent, "LOG_DIR", tmp_path / "Logs")
    p = launchagent.build_plist()
    assert p["Label"] == "com.dashx.mac-local-ai-os" and p["RunAtLoad"] is True
    assert p["ProgramArguments"][1:] == ["-m", "app.serve"]
    assert "/backend" in p["EnvironmentVariables"]["PYTHONPATH"]
    assert p["EnvironmentVariables"]["LOCAL_AI_SERVICE"] == "1"
    assert p["KeepAlive"] == {"SuccessfulExit": False}
    assert "/.venv/" not in p["EnvironmentVariables"]["PATH"]
    plistlib.dumps(p)  # valid plist
    st = launchagent.status()
    assert st["installed"] is False and st["needs_disk_access"] is False


def _fake_launchd(tmp_path, monkeypatch, busy, broken=False):
    """launchd that keeps the old copy for a while and refuses a new one until it is gone."""
    from types import SimpleNamespace
    monkeypatch.setattr(launchagent, "AGENTS_DIR", tmp_path / "LaunchAgents")
    monkeypatch.setattr(launchagent, "LOG_DIR", tmp_path / "Logs")
    monkeypatch.setattr(launchagent.sys, "platform", "darwin")
    monkeypatch.setattr(launchagent.shutil, "which", lambda n: "/bin/" + n)
    state = {"clock": 0, "new": False, "tries": 0}
    monkeypatch.setattr(launchagent.time, "sleep", lambda s: state.update(clock=state["clock"] + s))

    def launchctl(*args, timeout=15):
        old = state["clock"] < busy["print"]
        if args[0] == "print":
            up = old or state["new"]
            return SimpleNamespace(returncode=0 if up else 113, stdout="state = running\n", stderr="")
        if args[0] == "bootstrap":
            state["tries"] += 1
            if broken or state["clock"] < busy["bootstrap"]:
                return SimpleNamespace(returncode=5, stdout="", stderr="Bootstrap failed: 5: Input/output error\n")
            state["new"] = True
        return SimpleNamespace(returncode=0, stdout="", stderr="")
    monkeypatch.setattr(launchagent, "_launchctl", launchctl)
    return state


def test_install_waits_until_the_running_copy_is_gone(tmp_path, monkeypatch):
    state = _fake_launchd(tmp_path, monkeypatch, {"print": 6, "bootstrap": 9})
    assert launchagent.install()["loaded"] is True
    assert state["new"] and state["tries"] == 3 and state["clock"] >= 9


def test_install_still_reports_a_real_refusal(tmp_path, monkeypatch):
    state = _fake_launchd(tmp_path, monkeypatch, {"print": 0, "bootstrap": 0}, broken=True)
    with pytest.raises(RuntimeError, match="Input/output"):
        launchagent.install()
    assert state["tries"] == launchagent.BOOTSTRAP_TRIES


def test_launch_agent_detects_blocked_documents(tmp_path, monkeypatch):
    monkeypatch.setattr(launchagent, "AGENTS_DIR", tmp_path)
    monkeypatch.setattr(launchagent, "LOG_DIR", tmp_path)
    monkeypatch.setattr(launchagent, "loaded", lambda: {"state": "running", "pid": None, "last_exit": 1})
    launchagent.plist_path().write_bytes(plistlib.dumps(launchagent.build_plist()))
    (tmp_path / "backend-error.log").write_text("PermissionError: [Errno 1] Operation not permitted: 'app'\n")
    st = launchagent.status()
    assert st["installed"] and st["needs_disk_access"]
    assert st["access_programs"] == [launchagent.build_plist()["ProgramArguments"][0]]
    assert "/bin/zsh" not in st["access_programs"]


# ---- 171I updates --------------------------------------------------------------------------

def git(cwd, *args):
    subprocess.run(["git", "-C", str(cwd), *args], check=True, capture_output=True,
                   env={"GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t", "GIT_COMMITTER_NAME": "t",
                        "GIT_COMMITTER_EMAIL": "t@t", "PATH": "/usr/bin:/bin:/usr/local/bin"})


@pytest.fixture
def repos(tmp_path, monkeypatch):
    origin, local = tmp_path / "origin.git", tmp_path / "local"
    seed = tmp_path / "seed"
    (seed / "mission-control").mkdir(parents=True)
    (seed / "mission-control" / "VERSION").write_text("1.0.0\n")
    git(tmp_path, "init", "-q", "-b", "main", str(seed))
    git(seed, "add", ".")
    git(seed, "commit", "-qm", "1.0.0")
    git(tmp_path, "clone", "-q", "--bare", str(seed), str(origin))
    git(tmp_path, "clone", "-q", str(origin), str(local))
    monkeypatch.setattr(updates, "ROOT", local)
    monkeypatch.setattr(version, "VERSION_FILE", local / "mission-control" / "VERSION")
    return seed, origin, local


def test_update_check_and_apply(repos):
    seed, origin, local = repos
    c = updates.check()
    assert c["available"] is False and c["message"] == "Up to date."
    (seed / "mission-control" / "VERSION").write_text("1.0.1\n")
    (seed / "mission-control" / "notes.txt").write_text("fix")
    git(seed, "add", ".")
    git(seed, "commit", "-qm", "Fix things")
    git(seed, "push", "-q", str(origin), "main")
    c = updates.check()
    assert c["available"] and c["behind"] == 1 and c["new_version"] == "1.0.1"
    assert c["changes"][0]["subject"] == "Fix things"
    restarted = []
    r = updates.apply({}, lambda: restarted.append(1) or True)
    assert r["version"] == "1.0.1" and restarted == [1]


def test_update_refuses_to_overwrite_local_changes(repos):
    seed, origin, local = repos
    (local / "mission-control" / "VERSION").write_text("1.0.0-mine\n")
    with pytest.raises(RuntimeError, match="changed on this Mac"):
        updates.apply({}, lambda: True)


def test_update_without_online_repository(tmp_path, monkeypatch):
    git(tmp_path, "init", "-q", str(tmp_path / "r"))
    monkeypatch.setattr(updates, "ROOT", tmp_path / "r")
    c = updates.check()
    assert c["available"] is False and "Not connected" in c["message"]


def test_remote_url_credentials_are_hidden():
    assert updates._safe_url("https://user:ghp_secret@github.com/a/b.git") == "https://github.com/a/b.git"
    assert updates._safe_url("git@github.com:a/b.git") == "git@github.com:a/b.git"


# ---- 171J configuration --------------------------------------------------------------------

@pytest.fixture
def cfg(tmp_path, monkeypatch):
    from app.agents import store as agents
    from app.workflows import store as wf
    monkeypatch.setattr(config_io, "DATA_DIR", tmp_path)
    monkeypatch.setattr(config_io, "BACKUP_DIR", tmp_path / "config-import-backups")
    agents.close()
    monkeypatch.setattr(agents, "DB_PATH", tmp_path / "agents.sqlite3")
    wf.close()
    monkeypatch.setattr(wf, "DB_PATH", tmp_path / "workflows.sqlite3")
    yield tmp_path
    agents.close()
    wf.close()


def test_export_has_settings_agents_workflows_but_no_secrets(cfg):
    from app.agents import store as agents
    from app.workflows import store as wf
    (cfg / "currency.json").write_text(json.dumps({"currency": "PLN"}))
    (cfg / "users.json").write_text(json.dumps({"marek": {"password": "pbkdf2$x"}}))
    (cfg / "vault.json").write_text(json.dumps({"OPENAI": {"masked": "sk-…"}}))
    agents.save_agent({"id": "a1", "name": "Helper", "memory": "private notes", "tools": ["read_file"]})
    wf.insert("workflows", {"id": "w1", "name": "Daily", "enabled": True, "version": 1,
                            "created_at": wf.now(), "updated_at": wf.now()})
    wf.insert("versions", {"workflow_id": "w1", "version": 1, "definition": {"nodes": [], "edges": []},
                           "created_at": wf.now()})
    doc = config_io.export()
    text = json.dumps(doc)
    assert doc["format"] == config_io.FORMAT and doc["settings"] == {"currency.json": {"currency": "PLN"}}
    assert "pbkdf2" not in text and "vault" not in text and "private notes" not in text
    assert doc["agents"][0]["tools"] == ["read_file"] and doc["workflows"][0]["id"] == "w1"


def test_import_preview_and_apply_keeps_copies(cfg):
    from app.agents import store as agents
    from app.workflows import store as wf
    (cfg / "currency.json").write_text(json.dumps({"currency": "USD"}))
    doc = {"format": config_io.FORMAT, "app_version": "1.0.0",
           "settings": {"currency.json": {"currency": "PLN"}, "budgets.json": {"monthly": 10}},
           "agents": [{"id": "a2", "name": "Imported", "tools": []}],
           "workflows": [{"id": "w9", "name": "Imported flow", "definition": {"nodes": [], "edges": []}}]}
    p = config_io.preview(doc)
    changes = {(i["kind"], i["id"]): i["change"] for i in p["items"]}
    assert changes == {("setting", "currency.json"): "replace", ("setting", "budgets.json"): "new",
                       ("agent", "a2"): "new", ("workflow", "w9"): "new"}
    r = config_io.apply(doc, selected=["setting:currency.json", "agent:a2", "workflow:w9"])
    assert len(r["applied"]) == 3 and not (cfg / "budgets.json").exists()
    assert json.loads((cfg / "currency.json").read_text()) == {"currency": "PLN"}
    assert json.loads((cfg / "config-import-backups").glob("*/currency.json").__next__().read_text()) == {"currency": "USD"}
    assert agents.get_agent("a2")["name"] == "Imported"
    w = wf.get_workflow("w9")
    assert w["enabled"] in (0, False) and w["definition"] == {"nodes": [], "edges": []}  # imported flows start off
    assert config_io.preview(doc)["changes"] == 1  # only the unselected budgets.json is left


@pytest.mark.parametrize("doc,msg", [
    ({"format": "other"}, "not a Mac Local AI OS"),
    ({"format": config_io.FORMAT, "settings": {"../../.ssh/authorized_keys": {}}}, "Unexpected items"),
    ({"format": config_io.FORMAT, "settings": {"users.json": {}}}, "Unexpected items"),
    ({"format": config_io.FORMAT, "settings": {}, "agents": [{"name": "x"}]}, "agent without id"),
])
def test_import_rejects_bad_files(cfg, doc, msg):
    with pytest.raises(ValueError, match=msg):
        config_io.preview(doc)


# ---- 171L readiness ------------------------------------------------------------------------

def test_readiness_lists_checks(monkeypatch, tmp_path):
    from app.monitoring import backups
    monkeypatch.setattr(backups, "list_backups", lambda: [])
    monkeypatch.setattr(database, "DATA_DIR", tmp_path)
    r = readiness.checks(splash_ok=False)
    ids = {c["id"]: c for c in r["checks"]}
    assert {"version", "ui", "service", "databases", "backup", "restore", "sandbox", "disk", "model"} <= set(ids)
    assert ids["backup"]["ok"] is False and ids["backup"]["action"] == "recovery"
    assert r["ready"] is False and r["total"] >= 8


def test_recovery_check_makes_and_tests_a_backup(monkeypatch):
    from app.monitoring import backups
    calls = []
    monkeypatch.setattr(backups, "create_backup", lambda s, reason, verify=True: calls.append((reason, verify)) or {"name": "b1"})
    monkeypatch.setattr(backups, "restore_test", lambda s, n: {"ok": True, "summary": "5/5 checks passed", "checks": []})
    r = readiness.recovery_check({})
    assert calls == [("recovery-check", False)] and r["backup"] == "b1" and r["ok"]


# ---- 171C/E/F/G whole app: integration and security ----------------------------------------

@pytest.fixture
def app_client():
    from app.main import app
    return TestClient(app, base_url="http://127.0.0.1:8090", client=("127.0.0.1", 50000))


def test_system_api_end_to_end(app_client, cfg):
    r = app_client.get("/api/v1/system/overview", headers=HEADERS)
    assert r.status_code == 200 and r.json()["product"] == "Mac Local AI OS"
    exp = app_client.get("/api/v1/system/config/export", headers=HEADERS)
    assert exp.status_code == 200 and "attachment" in exp.headers["content-disposition"]
    prev = app_client.post("/api/v1/system/config/preview", headers=HEADERS, json={"doc": exp.json()})
    assert prev.status_code == 200 and prev.json()["changes"] == 0
    bad = app_client.post("/api/v1/system/config/preview", headers=HEADERS, json={"doc": {"format": "x"}})
    assert bad.status_code == 422
    db = app_client.get("/api/v1/system/database?check=true", headers=HEADERS)
    assert db.status_code == 200 and "databases" in db.json()
    h = app_client.get("/api/v1/health")
    assert h.json()["version"] == config.APP_VERSION and h.json()["mode"] in ("terminal", "service")


def test_every_api_route_needs_sign_in(app_client):
    from app.main import app
    open_routes = {"/api/v1/health", "/api/v1/info", "/api/v1/auth/session", "/api/v1/auth/status",
                   "/api/v1/auth/login", "/api/v1/auth/logout",
                   # public on purpose: other devices download these before they can sign in
                   "/api/v1/security/lan/ca.crt", "/api/v1/node-agent/script",
                   "/api/v1/node-agent/install",
                   # the browser returns here from an app's sign-in page; a one-time state value guards it
                   "/api/v1/app-catalog/oauth/callback"}
    checked = 0
    for path, ops in app.openapi()["paths"].items():
        if not path.startswith("/api/") or path in open_routes or "{" in path or "get" not in ops:
            continue
        r = app_client.get(path)
        assert r.status_code in (401, 403, 503), f"{path} answered {r.status_code} without sign-in"
        checked += 1
    assert checked > 40


def test_foreign_host_and_origin_are_refused(app_client):
    r = app_client.get("/api/v1/system/overview", headers={**HEADERS, "Host": "evil.example:8090"})
    assert r.status_code == 403
    r = app_client.get("/api/v1/system/overview", headers={**HEADERS, "Origin": "https://evil.example"})
    assert r.status_code == 403


def test_lan_device_cannot_reach_system_api():
    from app.main import app
    lan = TestClient(app, base_url="http://192.168.1.20:8090", client=("192.168.1.20", 50000))
    r = lan.get("/api/v1/system/overview", headers=HEADERS)
    assert r.status_code in (401, 403)
    r = lan.post("/api/v1/system/service/install", headers=HEADERS, json={})
    assert r.status_code in (401, 403)


def test_responses_are_compressed(app_client, cfg):
    r = app_client.get("/api/v1/system/config/export", headers={**HEADERS, "Accept-Encoding": "gzip"})
    assert r.status_code == 200
    big = app_client.get("/openapi.json", headers={**HEADERS, "Accept-Encoding": "gzip"})
    assert big.headers.get("content-encoding") == "gzip"


def test_ui_assets_cache_headers(tmp_path):
    import asyncio

    from app.main import UiFiles
    (tmp_path / "assets").mkdir()
    (tmp_path / "assets" / "app-1a2b3c.js").write_text("x")
    (tmp_path / "index.html").write_text("<html></html>")
    ui = UiFiles(directory=tmp_path, html=True)
    scope = {"type": "http", "method": "GET", "headers": [], "path": "/"}
    a = asyncio.run(ui.get_response("assets/app-1a2b3c.js", scope))
    i = asyncio.run(ui.get_response("", scope))
    assert "immutable" in a.headers["cache-control"] and i.headers["cache-control"] == "no-cache"


def test_live_feed_refuses_other_sites(app_client):
    from starlette.websockets import WebSocketDisconnect
    with pytest.raises(WebSocketDisconnect) as e:
        with app_client.websocket_connect("/ws/telemetry", headers={"Origin": "https://evil.example"}) as ws:
            ws.receive_text()
    assert e.value.code == 1008
    with pytest.raises(WebSocketDisconnect):
        with app_client.websocket_connect("/ws/telemetry", headers={"Host": "rebind.evil.example:8090"}) as ws:
            ws.receive_text()


# ---- 30 Diagnostics ------------------------------------------------------------------------

def test_redact_removes_secrets_and_home():
    from app.system import diagnostics as dg
    import os
    home = os.path.expanduser("~")
    text = dg.redact(f"key sk-abcdefghijklmnopqrstuv token=abc123456 Authorization: Bearer abcdefghij "
                     f"mail marek@example.com path {home}/Documents url https://x.test/?api_key=SECRET1&q=1")
    for bad in ("sk-abcdefghijklmnopqrstuv", "abc123456", "abcdefghij", "marek@example.com", "SECRET1", home + "/"):
        assert bad not in text
    assert "~/Documents" in text and "q=1" in text


def test_diagnostics_endpoints(client, data, monkeypatch):  # noqa: F811
    from app.system import diagnostics as dg
    from app.services import connections
    client.app.include_router(dg.router)
    make_db(data / "agents.sqlite3")

    async def health():
        return {"providers": [
            {"provider": "splash", "name": "Splash", "ok": False, "error": "Splash not reachable"},
            {"provider": "codex", "name": "Codex", "ok": False, "error": "Not installed on this Mac"},
            {"provider": "claude_code", "name": "Claude Code", "ok": True, "detail": "Signed in (claude.ai)"}]}
    monkeypatch.setattr(connections, "health_all", health)
    monkeypatch.setattr(dg, "services", lambda: [dg.item("service:splash", "Splash", "ok", "Running (pid 1).")])
    r = client.get("/api/v1/diagnostics", headers=HEADERS)
    assert r.status_code == 200, r.text
    d = r.json()
    checks = {c["id"]: c for g in d["groups"] for c in g["checks"]}
    assert checks["provider:splash"]["status"] == "bad"
    assert checks["provider:codex"]["status"] == "off"
    assert checks["provider:claude_code"]["status"] == "ok"
    assert checks["db:agents.sqlite3"]["status"] == "ok"
    assert "Python" in d["versions"] and sum(d["counts"].values()) == len(checks)
    rep = client.get("/api/v1/diagnostics/report", headers=HEADERS).json()
    assert rep["filename"].endswith(".md") and "[PROBLEM] Splash" in rep["text"]


# ---- 29 data retention and resource limits ------------------------------------------------

def test_retention_cleans_only_old_finished_items(tmp_path, monkeypatch):
    from datetime import datetime, timezone
    from app.agents import store as astore
    from app.system import retention
    monkeypatch.setattr(retention, "SETTINGS_FILE", tmp_path / "system-settings.json")
    monkeypatch.setattr(astore, "DB_PATH", tmp_path / "agents.sqlite3")
    old = astore.create_task("research", "old one")
    astore.set_task(old["id"], status="completed", finished_at="2026-01-01T00:00:00+00:00")
    running = astore.create_task("research", "still running")
    astore.set_task(running["id"], status="running")
    astore.ex("UPDATE tasks SET created_at='2026-01-01T00:00:00+00:00' WHERE id=?", (running["id"],))
    fresh = astore.create_task("research", "new one")
    astore.set_task(fresh["id"], status="completed", finished_at=astore.now())
    s = retention.settings()
    assert s["retention"]["agent_runs_days"] == 0 and s["limits"]["agent_workers"] == 2
    assert retention.run(s=s)["agent_runs_days"] == 0      # 0 days = keep forever
    s["retention"]["agent_runs_days"] = 30
    now = datetime(2026, 12, 17, tzinfo=timezone.utc)
    assert retention.run(dry=True, now=now, s=s)["agent_runs_days"] == 1
    assert astore.get_task(old["id"]) is not None
    assert retention.run(now=now, s=s)["agent_runs_days"] == 1
    assert astore.get_task(old["id"]) is None
    assert astore.get_task(running["id"]) and astore.get_task(fresh["id"])
    astore.close()


def test_data_settings_api_applies_worker_limit(client, tmp_path, monkeypatch):  # noqa: F811
    from app.agents.runtime import runtime
    from app.system import api as sysapi, retention
    monkeypatch.setattr(retention, "SETTINGS_FILE", tmp_path / "system-settings.json")
    monkeypatch.setattr(retention, "_conversations", lambda d, dry, now=None: 0)
    monkeypatch.setattr(retention, "_agent_runs", lambda d, dry, now=None: 3)
    monkeypatch.setattr(retention, "CLEANERS", {**retention.CLEANERS, "agent_runs_days": retention._agent_runs,
                                                "conversations_days": retention._conversations,
                                                "workflow_runs_days": lambda d, dry, now=None: 0,
                                                "notifications_days": lambda d, dry, now=None: 0})
    client.app.include_router(sysapi.router)
    body = {"retention": {"conversations_days": 365, "agent_runs_days": 90, "workflow_runs_days": 0,
                          "notifications_days": 30}, "limits": {"agent_workers": 4}}
    r = client.put("/api/v1/system/data-settings", headers=HEADERS, json=body)
    assert r.status_code == 200, r.text
    assert r.json()["retention"]["agent_runs_days"] == 90 and r.json()["would_remove"]["agent_runs_days"] == 3
    assert runtime.workers == 4
    bad = {**body, "limits": {"agent_workers": 20}}
    assert client.put("/api/v1/system/data-settings", headers=HEADERS, json=bad).status_code == 422
    runtime.workers = 2


def test_backup_password_reveal_only_on_this_mac(app_client, cfg, monkeypatch):
    from app.monitoring import backups
    monkeypatch.setattr(backups, "passphrase", lambda create=False: "s3cret-pass")
    r = app_client.post("/api/v1/backups/passphrase/reveal", headers=HEADERS)
    assert r.status_code == 200 and r.json()["passphrase"] == "s3cret-pass"
    assert r.headers["cache-control"] == "no-store" and r.json()["keychain_account"] == "backup-passphrase"
    from app.main import app
    lan = TestClient(app, base_url="http://192.168.1.20:8090", client=("192.168.1.20", 50000))
    assert lan.post("/api/v1/backups/passphrase/reveal", headers=HEADERS).status_code in (401, 403)
    assert app_client.post("/api/v1/backups/passphrase/reveal").status_code in (401, 403)


def test_recent_backup_says_yesterday_in_local_time(monkeypatch):
    from datetime import datetime, timedelta, timezone
    created = (datetime.now(timezone.utc) - timedelta(days=1, minutes=5)).isoformat()
    monkeypatch.setattr(readiness, "last_backup", lambda: {"created": created, "last_test": None})
    r = readiness.checks(True)
    ids = {c["id"]: c for c in r["checks"]}
    assert "yesterday" in ids["backup"]["detail"]
