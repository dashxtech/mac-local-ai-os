"""Phase 8 (169): history, energy, alerts, services, logs, backups and nodes."""
import json
import plistlib
import sqlite3
import time
from pathlib import Path

import pytest

from tests.test_gateway_persistence import HEADERS, client, fake  # noqa: F401
from app.monitoring import alerts, api, backups, history, metrics, nodes, services
from app.services import audit_log


@pytest.fixture
def hist(tmp_path, monkeypatch):
    history.close()
    monkeypatch.setattr(history, "DB_PATH", tmp_path / "telemetry.sqlite3")
    monkeypatch.setattr(history, "SETTINGS_FILE", tmp_path / "monitoring-settings.json")
    yield
    history.close()


# ---- 169A/B/C-F --------------------------------------------------------------------

def test_extract_reads_collectors():
    native = {
        "powermetrics": {"status": "available", "stale": False, "data": {
            "cpu": {"active_percent": 12.5}, "gpu": {"active_percent": 80, "frequency_mhz": 1400},
            "power": {"cpu_w": 3, "gpu_w": 40, "ane_w": 0, "combined_w": 43}, "thermal_pressure": "Nominal"}},
        "smc": {"status": "available", "stale": False, "data": {"metrics": {"cpu_temperature": {"value": 55.5}}}},
        "memory": {"status": "available", "stale": False, "data": {"physical": {"wired_bytes": 64 * 2**30},
                                                                    "pressure": {"raw_level": 1}}},
        "splash": {"status": "stale", "stale": True, "data": {"metrics": {"splash_frontend_active": 3}}},
    }
    v = metrics.extract({"cpu": {"utilization_percent": 20, "load_average": [2.5, 1, 1]},
                         "storage": {"free_bytes": 500 * 2**30, "utilization_percent": 40}}, native)
    assert v["power_total_w"] == 43 and v["gpu_active_percent"] == 80 and v["thermal_level"] == 0
    assert v["cpu_temp_c"] == 55.5 and v["mem_wired_gib"] == 64 and v["disk_free_gib"] == 500
    assert "splash_active" not in v  # stale sources are skipped


def test_rollup_query_and_retention(hist):
    now = 1_800_000_000 - 1_800_000_000 % 3600
    for i in range(0, 7200, 10):  # two hours of 10 s samples
        history.record({"cpu_percent": 10 + (i // 3600) * 20}, ts=now - 7200 + i)
    history.rollup(now)
    q = history.query(["cpu_percent"], 3600, now=now)
    assert q["resolution"] >= 10 and q["series"]["cpu_percent"][-1][1] == pytest.approx(30)
    d = history.query(["cpu_percent"], 86400, now=now)  # 1 min roll-ups
    assert d["resolution"] == 60 and len(d["series"]["cpu_percent"]) == 120
    w = history.query(["cpu_percent"], 7 * 86400, now=now)  # 15 min roll-ups
    assert w["resolution"] == 900 and len(w["series"]["cpu_percent"]) == 8
    # hourly roll-up averages
    rows = history.db().execute("SELECT vavg FROM rollup WHERE res=3600 ORDER BY bucket").fetchall()
    assert [round(r[0]) for r in rows] == [10, 30]
    history.save_settings({"retention_raw_hours": 1})
    history.rollup(now + 3600 * 3)
    assert history.db().execute("SELECT COUNT(*) FROM raw").fetchone()[0] == 0
    assert history.query(["cpu_percent"], 86400, now=now)["series"]["cpu_percent"]  # roll-ups remain


def test_energy(hist):
    now = 1_800_000_000 - 1_800_000_000 % 86400 + 12 * 3600
    history.save_settings({"electricity_price_per_kwh": 1.0, "idle_overhead_w": 0})
    for i in range(0, 4 * 3600, 10):
        history.record({"power_total_w": 100}, ts=now - 4 * 3600 + i)
    history.rollup(now)
    e = history.energy(1, now=now)
    assert e["total_kwh"] == pytest.approx(0.4, rel=0.02) and e["total_cost"] == pytest.approx(0.4, abs=0.01)


# ---- 169I ----------------------------------------------------------------------------------

def test_alert_fires_after_duration_and_resolves(hist, tmp_path, monkeypatch):
    monkeypatch.setattr(alerts, "RULES_FILE", tmp_path / "rules.json")
    sent = []
    eng = alerts.Engine(notify=lambda t, b, l: sent.append((t, l)))
    eng.evaluate({"cpu_temp_c": 99}, now=1000)
    assert alerts.list_alerts(True) == []  # needs 120 s
    eng.evaluate({"cpu_temp_c": 99}, now=1130)
    active = alerts.list_alerts(True)
    assert len(active) == 1 and active[0]["name"] == "CPU very hot" and sent[-1] == ("CPU very hot", "warning")
    eng.evaluate({"cpu_temp_c": 99}, now=1200)
    assert len(alerts.list_alerts()) == 1  # no duplicates while firing
    eng.evaluate({"cpu_temp_c": 60}, now=1300)
    assert alerts.list_alerts(True) == [] and sent[-1][0] == "Resolved: CPU very hot"
    with pytest.raises(ValueError):
        alerts.save_rules([{"name": "x", "metric": "nope", "op": ">", "threshold": 1, "level": "warning"}])


def test_alert_ends_when_its_service_or_rule_is_gone(hist, tmp_path, monkeypatch):
    monkeypatch.setattr(alerts, "RULES_FILE", tmp_path / "rules.json")
    sent = []
    eng = alerts.Engine(notify=lambda t, b, l: sent.append(t))
    down = {"svc_splash_up": 0.0, "cpu_temp_c": 99}
    eng.evaluate(down, now=1000)
    eng.evaluate(down, now=1130)
    assert {a["rule_id"] for a in alerts.list_alerts(True)} == {"splash-down", "cpu-hot"}
    eng.evaluate({}, now=1140)              # the service is gone; a temperature may only be late
    assert [a["rule_id"] for a in alerts.list_alerts(True)] == ["cpu-hot"]
    assert not any(t.startswith("Resolved") for t in sent)
    alerts.save_rules([dict(r, enabled=r["id"] != "cpu-hot") for r in alerts.DEFAULT_RULES])
    eng.evaluate({"cpu_temp_c": 99}, now=1150)
    assert alerts.list_alerts(True) == []


# ---- 169G/H ----------------------------------------------------------------------------------

@pytest.fixture
def launchd(tmp_path, monkeypatch):
    d = tmp_path / "LaunchDaemons"
    d.mkdir()
    logs = tmp_path / "logs"
    logs.mkdir()
    (logs / "splash.log").write_text("INFO started\nERROR model failed to load\nINFO ready\n")
    for label, extra in (("com.local.splash", {"StandardOutPath": str(logs / "splash.log")}),
                         ("com.local.openwebui", {"EnvironmentVariables": {"PORT": "8081"}}),
                         ("com.apple.unrelated", {})):
        with open(d / f"{label}.plist", "wb") as f:
            plistlib.dump({"Label": label, "ProgramArguments": ["/bin/true"], "KeepAlive": True, **extra}, f)
    monkeypatch.setattr(services, "PLIST_DIRS", [("system", d)])
    monkeypatch.setattr(services, "CONFIG_FILE", tmp_path / "services.json")
    calls = []

    def fake_run(cmd, timeout=15):
        calls.append(cmd)
        if cmd[-2:] == ["print", "system/com.local.splash"] or "print" in cmd:
            return 0, "state = running\n\tpid = 1\n\tlast exit code = 0\n"
        if "kickstart" in cmd and cmd[0].endswith("sudo"):
            return 1, "sudo: a password is required"
        return 0, ""
    monkeypatch.setattr(services, "run", fake_run)
    monkeypatch.setattr(services, "has_launchctl", lambda: True)
    monkeypatch.setattr(services.os, "geteuid", lambda: 501)  # a normal user, not root
    return calls


def test_service_discovery_status_and_control(launchd):
    svcs = services.discover()
    assert set(svcs) == {"splash", "openwebui"}
    assert svcs["openwebui"]["health_url"] == "http://127.0.0.1:8081/health"
    assert services.launchd_state(svcs["splash"])["state"] == "running"
    with pytest.raises(PermissionError, match="install-service-control"):
        services.control(svcs["splash"], "restart")
    rule = services.sudoers_rule("marek")
    assert rule.startswith("marek ALL=(root) NOPASSWD: ") and "/bin/launchctl kickstart -k system/com.local.splash" in rule


def test_logs_tail_filters(launchd):
    src = next(s for s in services.log_sources() if s["id"].startswith("splash:"))
    r = services.tail(src["id"], 100, level="error")
    assert [x["text"] for x in r["lines"]] == ["ERROR model failed to load"]
    assert services.tail(src["id"], 100, query="ready")["lines"][0]["level"] == "info"
    with pytest.raises(KeyError):
        services.tail("../../etc/passwd")


# ---- 169J/K ----------------------------------------------------------------------------------

@pytest.fixture
def bk(tmp_path, monkeypatch):
    data, cfg = tmp_path / "data", tmp_path / "cfg"
    data.mkdir()
    cfg.mkdir()
    db = sqlite3.connect(data / "agents.sqlite3")
    db.execute("CREATE TABLE t (x)")
    db.execute("INSERT INTO t VALUES (42)")
    db.commit()
    db.close()
    (data / "settings.json").write_text('{"a": 1}')
    (cfg / "splash-api-key").write_text("SECRET")
    (cfg / "profile.json").write_text("{}")
    monkeypatch.setattr(backups, "DATA_DIR", data)
    monkeypatch.setattr(backups, "SETTINGS_FILE", data / "backup-settings.json")
    monkeypatch.setattr(backups, "STAGING", tmp_path / ".restore-staging")
    monkeypatch.setattr(backups, "MARKER", tmp_path / ".restore-pending.json")
    monkeypatch.setattr(backups, "set_roots", lambda: {"data": data, "config": cfg, "openwebui": tmp_path / "none"})
    monkeypatch.setenv("LOCAL_AI_VAULT_DIR", str(tmp_path / "vault"))
    backups.save_settings({"destination": str(tmp_path / "out"), "keep": 2})
    return tmp_path


def test_backup_without_encryption_skips_secrets_and_passes_restore_test(bk):
    side = backups.create_backup({}, "test")
    names = {f["path"] for f in json.loads(_manifest(bk / "out" / side["name"]))["files"]}
    assert "data/agents.sqlite3" in names and "config/profile.json" in names
    assert "config/splash-api-key" not in names
    r = backups.restore_test({}, side["name"])
    assert r["ok"], r
    assert backups.list_backups()[0]["last_test"]["ok"] is True


def _manifest(archive):
    import tarfile
    with tarfile.open(archive) as t:
        return t.extractfile("manifest.json").read()


def test_encrypted_backup_includes_secrets_and_restores(bk):
    backups.save_settings({"encrypt": True})
    side = backups.create_backup({}, "test")
    assert side["name"].endswith(".tar.gz.enc") and side["encrypted"]
    assert backups.restore_test({}, side["name"])["ok"]
    # tampering is detected
    archive = bk / "out" / side["name"]
    raw = bytearray(archive.read_bytes())
    raw[-5] ^= 0xFF
    archive.write_bytes(bytes(raw))
    assert backups.restore_test({}, side["name"])["ok"] is False


def test_retention_and_staged_restore(bk, monkeypatch):
    names = []
    for _ in range(3):
        names.append(backups.create_backup({}, "test")["name"])
        time.sleep(1.1)
    assert [b["name"] for b in backups.list_backups()] == names[:0:-1]  # keep=2, newest first
    data = backups.DATA_DIR
    db = sqlite3.connect(data / "agents.sqlite3")
    db.execute("DELETE FROM t")
    db.commit()
    db.close()
    backups.stage_restore({}, names[-1])
    r = backups.apply_pending_restore()
    assert r and Path(r["previous_data"]).is_dir()
    assert sqlite3.connect(data / "agents.sqlite3").execute("SELECT x FROM t").fetchone() == (42,)
    with pytest.raises(KeyError):
        backups.resolve("../etc")


# ---- 169L/M ----------------------------------------------------------------------------------

@pytest.fixture
def nd(client, tmp_path, monkeypatch):  # noqa: F811
    monkeypatch.setattr(nodes, "NODES_FILE", tmp_path / "nodes.json")
    monkeypatch.setattr(audit_log, "AUDIT_FILE", tmp_path / "audit.jsonl")
    for r in api.ROUTERS:
        client.app.include_router(r)
    return client


def info(cpu, models, url="http://192.168.1.20:11434/v1"):
    return {"hostname": "gpu1", "os": "Linux", "cpu_percent": cpu, "mem_total_bytes": 100, "mem_available_bytes": 50,
            "models": models, "serve_url": url, "gpus": [{"name": "RTX", "utilization_percent": 10}]}


def test_node_enrollment_heartbeat_and_scheduling(nd):
    c = nd
    code = c.post("/api/v1/nodes/enroll", headers=HEADERS).json()["code"]
    assert c.post("/api/v1/node-agent/register", json={"code": "WRONG-CODE", "name": "x"}).status_code == 403
    r = c.post("/api/v1/node-agent/register", json={"code": code, "name": "GPU One", "info": info(10, ["llama3"])})
    assert r.status_code == 201
    token = r.json()["token"]
    assert c.post("/api/v1/node-agent/register", json={"code": code, "name": "again"}).status_code == 403  # one-time
    code2 = c.post("/api/v1/nodes/enroll", headers=HEADERS).json()["code"]
    t2 = c.post("/api/v1/node-agent/register", json={"code": code2, "name": "GPU Two", "info": info(90, ["llama3", "qwen"])}).json()["token"]
    assert c.post("/api/v1/node-agent/heartbeat", json=info(5, ["llama3"]), headers={"Authorization": "Bearer nope"}).status_code == 401
    assert c.post("/api/v1/node-agent/heartbeat", json=info(5, ["llama3"]), headers={"Authorization": f"Bearer {token}"}).status_code == 200
    listing = c.get("/api/v1/nodes", headers=HEADERS).json()
    assert {n["id"] for n in listing["nodes"]} == {"gpu-one", "gpu-two"} and all(n["online"] for n in listing["nodes"])
    assert "token_hash" not in json.dumps(listing)
    assert nodes.pick("llama3")["best"]["id"] == "gpu-one"  # less busy
    assert nodes.pick("qwen")["best"]["id"] == "gpu-two"     # only one with the model
    assert nodes.pick("missing")["best"] is None
    from app.services import connections
    assert connections.get_provider("conn:node-auto", "qwen").id == "conn:node-auto"
    assert connections.get_provider("conn:node-gpu-one").local is True
    assert "node-auto" in {x["id"] for x in nodes.connections()}
    # public URLs are never accepted as node endpoints
    c.post("/api/v1/node-agent/heartbeat", json=info(5, ["x"], url="http://8.8.8.8/v1"), headers={"Authorization": f"Bearer {t2}"})
    assert nodes.load()["nodes"]["gpu-two"]["info"]["serve_url"] is None
    assert c.delete("/api/v1/nodes/gpu-one", headers=HEADERS).status_code == 204
    assert c.post("/api/v1/node-agent/heartbeat", json={}, headers={"Authorization": f"Bearer {token}"}).status_code == 401


def test_health_url_follows_the_bound_address(monkeypatch):
    from app.monitoring import services
    monkeypatch.setattr(services, "listen_addresses", lambda port: {"192.168.7.55"})
    assert services.better_url("http://127.0.0.1:8080/health") == "http://192.168.7.55:8080/health"
    monkeypatch.setattr(services, "listen_addresses", lambda port: {"*"})
    assert services.better_url("http://127.0.0.1:8080/health") is None
    assert services.better_url("http://10.0.0.5:8080/health") is None


def test_logs_hide_routine_requests(tmp_path, monkeypatch):
    from app.monitoring import services
    log = tmp_path / "w.log"
    log.write_text('2026 INFO | 192.168.7.53:1 - "GET /_app/version.json HTTP/1.1" 200\n'
                   '2026 ERROR | model failed\n'
                   'INFO: 127.0.0.1:2 - "POST /api/chat HTTP/1.1" 500 Internal Server Error\n'
                   'INFO: 127.0.0.1:3 - "GET /health HTTP/1.1" 200 OK\n')
    monkeypatch.setattr(services, "log_sources", lambda: [{"id": "w", "name": "w", "path": str(log), "kind": "service"}])
    r = services.tail("w")
    assert [l["text"][-20:] for l in r["lines"]] == ["2026 ERROR | model failed"[-20:], '500 Internal Server Error'[-20:]]
    assert r["hidden_routine"] == 2
    assert len(services.tail("w", routine=True)["lines"]) == 4


def test_every_backup_is_tested_and_skips_reinstallable_programs(bk):
    data = backups.DATA_DIR
    (data / "tts-venv" / "lib").mkdir(parents=True)
    (data / "tts-venv" / "pyvenv.cfg").write_text("home = x")
    (data / "tts-venv" / "lib" / "big.py").write_text("x")
    (data / "helper-env").mkdir()
    (data / "helper-env" / "pyvenv.cfg").write_text("home = x")
    (data / "downloads").mkdir()
    (data / "downloads" / "container.pkg").write_text("x")
    (data / "tts-voices").mkdir()
    (data / "tts-voices" / "own-pl-1.wav").write_text("my voice")
    side = backups.create_backup({}, "scheduled")
    names = {f["path"] for f in json.loads(_manifest(bk / "out" / side["name"]))["files"]}
    assert "data/tts-voices/own-pl-1.wav" in names
    assert not [n for n in names if n.startswith(("data/tts-venv", "data/helper-env", "data/downloads"))]
    assert side["last_test"]["ok"] is True
    assert backups.list_backups()[0]["last_test"]["ok"] is True
    assert backups.create_backup({}, "recovery-check", verify=False)["last_test"] is None


# ---- one-line node installer ------------------------------------------------------------------

def test_reinstalled_agent_keeps_its_node(nd):
    first = nd.post("/api/v1/nodes/enroll", headers=HEADERS).json()
    t1 = nd.post("/api/v1/node-agent/register", json={"code": first["code"], "name": "srv"}).json()
    second = nd.post("/api/v1/nodes/enroll", headers=HEADERS).json()
    t2 = nd.post("/api/v1/node-agent/register", json={"code": second["code"], "name": "srv"},
                 headers={"Authorization": f"Bearer {t1['token']}"}).json()
    listing = nd.get("/api/v1/nodes", headers=HEADERS).json()["nodes"]
    assert t2["node_id"] == t1["node_id"] and len(listing) == 1
    assert listing[0]["enroll_id"] == second["enroll_id"] != first["enroll_id"]
    assert nodes.authenticate(t1["token"]) is None and nodes.authenticate(t2["token"]) == t2["node_id"]


def test_install_script_and_pin(nd, tmp_path, monkeypatch):
    from app.services import lan
    monkeypatch.setattr(lan, "TLS_DIR", tmp_path / "tls")
    assert nd.get("/api/v1/node-agent/install").status_code == 404  # no certificate yet
    lan.generate_certificate(["my-mac.local", "192.168.1.10"])
    monkeypatch.setattr(lan, "settings", lambda: {"enabled": True, "port": 8443, "hosts": ["my-mac.local", "192.168.1.10"]})
    monkeypatch.setattr(lan, "detect_hosts", lambda: ["my-mac.local", "192.168.1.10"])
    script = nd.get("/api/v1/node-agent/install").text
    assert script.startswith("#!/bin/sh") and "@@" not in script
    assert (tmp_path / "tls" / "ca.crt").read_text().strip() in script and "PRIVATE KEY" not in script
    e = nd.post("/api/v1/nodes/enroll", headers=HEADERS).json()
    assert e["servers"][0] == "https://192.168.1.10:8443" and len(e["pin"]) == len("sha256//") + 44
    assert e["code"] not in script and e["lan_ready"] is False  # nothing listens in tests


def test_agent_finds_engine_open_to_the_lan_or_only_local(monkeypatch):
    import importlib.util
    spec = importlib.util.spec_from_file_location("local_ai_node", api.AGENT_FILE)
    agent = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(agent)
    monkeypatch.setattr(agent, "lan_ip", lambda server: "192.168.1.20")
    up = {"http://192.168.1.20:11434/v1": ["llama3"]}
    monkeypatch.setattr(agent, "models", up.get)
    assert agent.find_engine("https://x:8443") == ("http://192.168.1.20:11434/v1", ["llama3"], None)
    up.clear()
    up["http://127.0.0.1:11434/v1"] = ["llama3"]
    assert agent.find_engine("https://x:8443") == (None, [], "Ollama")
    up.clear()
    assert agent.find_engine("https://x:8443") == (None, [], None)


def test_expired_and_used_codes_say_what_happened(nd, monkeypatch):
    def register(code):
        return nd.post("/api/v1/node-agent/register", json={"code": code, "name": "srv"})
    code = nodes.new_code()[0]
    assert register(code).status_code == 201
    assert "already used" in register(code).json()["detail"]
    code = nodes.new_code()[0]
    real = nodes.time.time
    monkeypatch.setattr(nodes.time, "time", lambda: real() + nodes.CODE_TTL + 5)
    assert not nodes.pairing_open()
    r = register(code)
    assert r.status_code == 403 and "has expired" in r.json()["detail"]


def test_agent_reports_every_disk(nd, monkeypatch):
    import importlib.util
    spec = importlib.util.spec_from_file_location("local_ai_node", api.AGENT_FILE)
    agent = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(agent)
    gb = 1024 ** 3
    monkeypatch.setattr(agent, "usage", lambda mount, name: {"name": name, "mount": mount, "total_bytes": 250 * gb, "free_bytes": 11 * gb})
    tree = [{"name": "sda", "type": "disk", "size": 256 * gb, "mountpoints": [None], "children": [
                {"name": "sda1", "type": "part", "size": gb, "fstype": "vfat", "mountpoints": ["/boot/efi"]},
                {"name": "sda2", "type": "part", "size": 250 * gb, "fstype": "ext4", "mountpoints": ["/var/lib/local-ai-node", "/"]},
                {"name": "sda3", "type": "part", "size": 5 * gb, "fstype": "swap", "mountpoints": ["[SWAP]"]}]},
            {"name": "sdb", "type": "disk", "size": 500 * gb, "fstype": None, "mountpoints": [None]},
            {"name": "sr0", "type": "rom", "size": 3 * gb, "mountpoints": [None]}]
    found = {d["name"]: d for d in agent.linux_disks(tree)}
    assert found["sda2"]["mount"] == "/" and "sda3" not in found and "sr0" not in found
    assert found["sdb"] == {"name": "sdb", "mount": None, "total_bytes": 500 * gb, "state": "empty"}
    tree[1]["fstype"] = "ext4"
    assert {d["name"]: d for d in agent.linux_disks(tree)}["sdb"]["state"] == "not mounted"
    assert any(d["mount"] == "/" for d in agent.disks())
    clean = nodes.clean_info({"disks": [found["sdb"], "junk", {"name": "x", "total_bytes": True}]})["disks"]
    assert clean[0]["state"] == "empty" and "mount" not in clean[0] and clean[1] == {"name": "x"}
    assert nodes.clean_info({"disks": 5})["disks"] == []
    assert nd.get("/api/v1/nodes", headers=HEADERS).json()["agent_version"] == agent.VERSION


def test_node_memory_load_and_default_model(nd, monkeypatch):
    import httpx
    from app.monitoring import node_memory
    memory, asked = [], []

    def ollama(request):
        if request.url.path == "/api/ps":
            return httpx.Response(200, json={"models": [{"name": m, "size": 5} for m in memory]})
        body = json.loads(request.content)
        asked.append(body)
        memory[:] = [] if body["keep_alive"] == 0 else [body["model"]]
        return httpx.Response(200, json={"done": True})
    monkeypatch.setattr(node_memory, "TRANSPORT", httpx.MockTransport(ollama))
    monkeypatch.setattr(node_memory, "STATE", {})
    monkeypatch.setattr(node_memory, "JOBS", {})
    code = nd.post("/api/v1/nodes/enroll", headers=HEADERS).json()["code"]
    token = nd.post("/api/v1/node-agent/register", json={"code": code, "name": "srv", "info": info(5, ["a", "b"])}).json()["token"]
    beat = lambda: nd.post("/api/v1/node-agent/heartbeat", json=info(5, ["a", "b"]),  # noqa: E731
                           headers={"Authorization": f"Bearer {token}"})
    conn = lambda: {c["id"]: c["default_model"] for c in nodes.connections()}  # noqa: E731
    assert nd.post("/api/v1/nodes/srv/load", headers=HEADERS, json={"model": "b"}).status_code == 409  # not known yet
    beat()
    assert conn() == {"node-srv": "a"}   # one node: no "best available"
    assert nd.post("/api/v1/nodes/srv/load", headers=HEADERS, json={"model": "x"}).status_code == 404
    with nd:  # one event loop, so the background load can finish
        assert nd.post("/api/v1/nodes/srv/load", headers=HEADERS, json={"model": "b"}).status_code == 202
        for _ in range(50):
            m = nd.get("/api/v1/nodes", headers=HEADERS).json()["nodes"][0]["memory"]
            if m["loaded"]:
                break
        assert m["loading"] is None and m["loaded"][0]["name"] == "b" and asked[-1]["keep_alive"] == -1
    assert conn() == {"node-srv": "b"}  # the one in memory, not the first of the list
    assert "in memory" in nodes.pick("b")["best"]["reason"]
    assert nd.post("/api/v1/nodes/srv/unload", headers=HEADERS, json={"model": "b"}).json()["loaded"] == []
    assert conn()["node-srv"] == "a"


def test_node_load_survives_a_stopped_chat(tmp_path, monkeypatch):
    import asyncio
    import httpx
    from app.monitoring import node_memory
    from app.system import autoreload
    monkeypatch.setattr(nodes, "NODES_FILE", tmp_path / "nodes.json")
    monkeypatch.setattr(node_memory, "STATE", {})
    monkeypatch.setattr(node_memory, "JOBS", {})
    url = "http://192.168.1.20:11434/v1"
    nodes.save({"codes": {}, "nodes": {"srv": {"id": "srv", "name": "srv", "last_seen": time.time(), "info": {"serve_url": url, "models": ["a"]}}}})
    memory, loads = [], []

    async def scenario():
        gate = asyncio.Event()

        async def ollama(request):
            if request.url.path == "/api/ps":
                return httpx.Response(200, json={"models": [{"name": m} for m in memory]})
            loads.append(json.loads(request.content))
            await gate.wait()
            memory.append("a")
            return httpx.Response(200, json={})
        monkeypatch.setattr(node_memory, "TRANSPORT", httpx.MockTransport(ollama))
        chat = asyncio.create_task(node_memory.ensure(url, "a"))
        await asyncio.sleep(0.05)
        assert autoreload.busy()
        chat.cancel()                                   # page closed or Stop pressed
        await asyncio.gather(chat, return_exceptions=True)
        second = asyncio.create_task(node_memory.ensure(url, "a"))   # joins the same load
        await asyncio.sleep(0.05)
        assert not second.done() and len(loads) == 1 and "keep_alive" not in loads[0]
        gate.set()
        await second
        assert node_memory.loaded("srv") == ["a"] and not autoreload.busy()
        await node_memory.ensure(url, "a")              # in memory: nothing to do
        await node_memory.ensure("http://192.168.1.99:1/v1", "a")
        assert len(loads) == 1
    asyncio.run(scenario())


def test_node_kept_models_come_back_and_can_be_the_only_choice(tmp_path, monkeypatch):
    import asyncio
    import httpx
    from app.monitoring import node_memory
    monkeypatch.setattr(nodes, "NODES_FILE", tmp_path / "nodes.json")
    for name in ("STATE", "JOBS", "RESTORED"):
        monkeypatch.setattr(node_memory, name, {})
    url = "http://192.168.1.20:11434/v1"
    nodes.save({"codes": {}, "nodes": {"srv": {"id": "srv", "name": "srv", "last_seen": time.time(), "enabled": True,
                                               "info": {"serve_url": url, "models": ["a", "b", "c"]}}}})
    memory, loads, room = [], [], [3]

    def ollama(request):
        if request.url.path == "/api/ps":
            return httpx.Response(200, json={"models": [{"name": m} for m in memory]})
        loads.append(json.loads(request.content)["model"])
        memory[:] = [*memory, loads[-1]][-room[0]:]
        return httpx.Response(200, json={})
    monkeypatch.setattr(node_memory, "TRANSPORT", httpx.MockTransport(ollama))

    async def beats(n):
        for _ in range(n):
            await node_memory.heartbeat("srv", url)
            await asyncio.sleep(0.02)

    asyncio.run(beats(2))
    assert loads == []                          # nothing marked to keep
    nodes.set_keep("srv", "b", True)
    nodes.set_keep("srv", "c", True)
    nodes.update("srv", main_model="c")
    asyncio.run(beats(4))
    assert loads == ["c", "b"]                  # main model first, each once
    memory.clear()                              # Ollama restarted, now with room for one model
    room[0] = 1
    asyncio.run(beats(6))
    assert loads == ["c", "b", "c", "b"]        # no endless swapping
    models = lambda: next(c for c in nodes.connections() if c["id"] == "node-srv")  # noqa: E731
    assert models()["models"] == ["a", "b", "c"] and models()["default_model"] == "c"
    nodes.update("srv", kept_only=True)
    assert models()["models"] == ["c", "b"] and nodes.pick("a")["best"] is None
    nodes.set_keep("srv", "b", False)
    assert models()["models"] == ["c"]
    with pytest.raises(ValueError):
        nodes.update("srv", main_model="zzz")


def test_node_can_skip_thinking(tmp_path, monkeypatch):
    import asyncio
    import httpx
    from app.providers import http_api
    from app.services import connections
    monkeypatch.setattr(nodes, "NODES_FILE", tmp_path / "nodes.json")
    nodes.save({"codes": {}, "nodes": {"srv": {"id": "srv", "name": "srv", "last_seen": time.time(), "enabled": True,
                                               "info": {"serve_url": "http://192.168.1.20:11434/v1", "models": ["a"]}}}})
    sent = []

    def engine(request):
        sent.append(json.loads(request.content).get("reasoning_effort"))
        return httpx.Response(200, json={"choices": []})
    monkeypatch.setattr(http_api.OpenAICompatProvider, "client", lambda self, *a: httpx.AsyncClient(
        transport=httpx.MockTransport(engine), base_url="http://192.168.1.20:11434/v1"))

    async def ask(provider, **extra):
        p = connections.get_provider(provider, "a")
        await p.completion({"model": "a", **extra})
        async for _ in p.stream({"model": "a", **extra}):
            pass
    asyncio.run(ask("conn:node-srv"))
    nodes.update("srv", skip_thinking=True)
    asyncio.run(ask("conn:node-srv"))
    asyncio.run(ask("conn:node-auto"))
    asyncio.run(ask("conn:node-srv", reasoning_effort="high"))   # the chat decides
    assert sent == [None, None, "none", "none", "none", "none", "high", "high"]


def test_power_setup_is_offered_only_until_power_readings_work():
    from app.monitoring import api
    from app.services.native import NativeTelemetry
    native = NativeTelemetry()
    assert api.power_setup(native) is None              # still starting
    native.failure("powermetrics", "no")
    cmd = api.power_setup(native)
    assert cmd.startswith('sudo "') and cmd.endswith('/scripts/install-power-readings.sh"')
    assert api.Path(cmd.split('"')[1]).is_file()
    native.publish("powermetrics", {"cpu": 1})
    assert api.power_setup(native) is None
    assert api.power_setup(None) is None


def test_power_setup_script_allows_exactly_the_collector_command():
    import importlib.util
    from app.core.config import BASE_DIR, COLLECTORS_DIR
    spec = importlib.util.spec_from_file_location(
        "supervisor_config", COLLECTORS_DIR / "powermetrics" / "stable-v2" / "supervisor_config.py")
    conf = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(conf)
    wanted = " ".join(conf.COMMAND[2:]).replace(",", "\\\\,")      # commas are escaped in sudoers
    assert f"NOPASSWD: {wanted}\"" in (BASE_DIR / "scripts" / "install-power-readings.sh").read_text()


def test_setup_scripts_write_one_rule_file_per_account():
    from app.core.config import BASE_DIR
    for name in ("install-power-readings.sh", "install-service-control.sh"):
        text = (BASE_DIR / "scripts" / name).read_text()
        assert 'install -m 0440 -o root -g wheel "$tmp" "/etc/sudoers.d/' in text and '-$USER_ID"' in text
        assert 'USER_NAME="${SUDO_USER:-${1:-}}"' in text


def test_control_ready_needs_a_rule_for_every_system_service(launchd, monkeypatch, tmp_path):
    out = {"text": "User x may run the following commands:\n (root) NOPASSWD: /usr/bin/powermetrics --samplers cpu_power\n (ALL) ALL"}
    monkeypatch.setattr(services, "run", lambda cmd, timeout=15: (0, out["text"]))
    assert services.control_ready() is False            # the power rule alone says nothing about services
    out["text"] = "(root) NOPASSWD: /bin/launchctl kickstart -k system/com.local.splash, /bin/launchctl bootout system/com.local.splash"
    assert services.control_ready() is False            # Open WebUI is missing
    out["text"] += ", /bin/launchctl kickstart -k\n    system/com.local.openwebui"
    assert services.control_ready() is True
    monkeypatch.setattr(services, "PLIST_DIRS", [("system", tmp_path / "empty")])
    out["text"] = "sudo: a password is required"
    assert services.control_ready() is True             # nothing here needs an administrator


def test_system_service_asks_macos_for_the_password_on_this_mac(launchd, monkeypatch):
    from app.system import admin_prompt
    asked = []
    monkeypatch.setattr(admin_prompt, "available", lambda: True)
    monkeypatch.setattr(admin_prompt, "run", lambda argv, prompt: asked.append((argv, prompt)) or "ok")
    svc = services.discover()["splash"]
    assert services.control(svc, "restart", ask=True) == "ok"
    assert asked[0][0] == ["/bin/launchctl", "kickstart", "-k", "system/com.local.splash"]
    with pytest.raises(PermissionError):                # from another device or the watchdog: no window
        services.control(svc, "restart")
    assert len(asked) == 1


def test_admin_prompt_passes_arguments_separately_and_explains_cancel(monkeypatch, tmp_path):
    from types import SimpleNamespace
    from app.system import admin_prompt
    seen = []
    answer = SimpleNamespace(returncode=0, stdout="Done\n", stderr="")

    def fake(cmd, **kw):
        seen.append((cmd, Path(cmd[-2]).read_text()))
        return answer
    monkeypatch.setattr(admin_prompt, "available", lambda: True)
    monkeypatch.setattr(admin_prompt.subprocess, "run", fake)
    script = tmp_path / "a b.sh"
    script.write_text("echo hi")
    assert admin_prompt.run_script(script, "Why") == "Done"
    cmd, text = seen[0]
    assert cmd[-4:-2] == ["Why", "/bin/bash"] and cmd[-2].endswith("/a b.sh") and text == "echo hi"
    assert not Path(cmd[-2]).exists()                   # the copy is removed
    answer.returncode, answer.stderr = 1, "0:5: execution error: User canceled. (-128)"
    with pytest.raises(admin_prompt.AdminError, match="closed the password window"):
        admin_prompt.run_script(script, "Why")
    answer.stderr = "12:90: execution error: No Local AI services found. (1)"
    with pytest.raises(admin_prompt.AdminError, match="^No Local AI services found.$"):
        admin_prompt.run_script(script, "Why")


def test_service_of_another_account_is_found_on_the_lan_address(monkeypatch):
    monkeypatch.setattr(services, "listen_addresses", lambda port: set())
    monkeypatch.setattr(services, "own_addresses", lambda port: {"192.168.7.55"})
    assert services.better_url("http://127.0.0.1:8080/health") == "http://192.168.7.55:8080/health"


def test_system_services_of_another_account_are_not_listed(monkeypatch, tmp_path):
    from types import SimpleNamespace
    for label, user in (("com.local.splash", "anna"), ("com.local.openwebui", "me"), ("com.local.ollama", "_ollama"),
                        ("com.local.other", None)):
        with open(tmp_path / f"{label}.plist", "wb") as f:
            plistlib.dump({"Label": label, "ProgramArguments": ["/bin/true"], **({"UserName": user} if user else {})}, f)
    monkeypatch.setattr(services, "PLIST_DIRS", [("system", tmp_path)])
    monkeypatch.setattr(services, "CONFIG_FILE", tmp_path / "services.json")
    monkeypatch.setattr(services, "me", lambda: "me")
    monkeypatch.setattr(services.os, "geteuid", lambda: 502)
    monkeypatch.setattr(services.pwd, "getpwnam", lambda u: SimpleNamespace(pw_uid={"anna": 501, "_ollama": 260}[u]))
    assert set(services.discover()) == {"openwebui", "ollama", "other"}
