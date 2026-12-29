"""164F/G/K: users, roles, LAN access guard, certificates."""
import asyncio
import json
import shutil

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from tests.test_gateway_persistence import HEADERS  # noqa: F401
from app.services import ai_gateway, audit_log, auth, conversation_store, lan, users, vault, policies
from app.services.conversations import router as conversations_router

LAN_URL = "https://mymac.local:8443"


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.setattr(users, "USERS_FILE", tmp_path / "users.json")
    monkeypatch.setattr(users, "ITERATIONS", 1000)
    monkeypatch.setattr(users, "FAILS", {})
    monkeypatch.setattr(lan, "SETTINGS_FILE", tmp_path / "settings.json")
    monkeypatch.setattr(lan, "TLS_DIR", tmp_path / "tls")
    monkeypatch.setattr(lan, "detect_hosts", lambda: ["mymac.local", "192.168.1.10"])
    monkeypatch.setattr(audit_log, "AUDIT_FILE", tmp_path / "audit.jsonl")
    monkeypatch.setattr(vault, "META_FILE", tmp_path / "vault.json")
    monkeypatch.setattr(policies, "POLICIES_FILE", tmp_path / "policies.json")
    monkeypatch.setenv("LOCAL_AI_VAULT_DIR", str(tmp_path / "vault"))

    monkeypatch.setattr(conversation_store, "DB_PATH", tmp_path / "conversations.sqlite3")
    asyncio.run(conversation_store.initialize_database())

    app = FastAPI()
    for r in (auth.router, users.router, lan.router, vault.router,
              ai_gateway.router, conversations_router, policies.router):
        app.include_router(r)
    app.add_middleware(lan.LanGuard)

    @app.get("/api/v1/telemetry/latest")
    def telemetry():
        return {"ok": True}

    @app.get("/index.html")
    def page():
        return {"page": True}

    return app


def local(app):
    return TestClient(app, base_url="http://127.0.0.1:8090",
                      client=("127.0.0.1", 50000))


def remote(app, url=LAN_URL):
    return TestClient(app, base_url=url, client=("192.168.1.20", 50000))


def enable_lan(tmp_path):
    (tmp_path / "settings.json").write_text(json.dumps(
        {"lan": {"enabled": True, "port": 8443,
                 "hosts": ["mymac.local", "192.168.1.10"]}}))


def add_user(c, name, role, password="correct horse battery"):
    r = c.post("/api/v1/users", headers=HEADERS,
               json={"username": name, "password": password, "role": role})
    assert r.status_code == 201, r.text


def test_password_hashing():
    h = users.hash_password("secret-password", iterations=1000)
    assert users.verify_password("secret-password", h)
    assert not users.verify_password("wrong", h)
    assert "secret" not in h


def test_lan_disabled_blocks_everything(env):
    c = remote(env)
    assert c.get("/api/v1/telemetry/latest").status_code == 403
    assert c.post("/api/v1/auth/login",
                  json={"username": "a", "password": "b"}).status_code == 403


def test_lan_requires_https_and_known_host(env, tmp_path):
    enable_lan(tmp_path)
    assert remote(env, "http://mymac.local:8443").get(
        "/api/v1/telemetry/latest").status_code == 403
    assert remote(env, "https://evil.example:8443").get(
        "/api/v1/telemetry/latest").status_code == 403
    r = remote(env).get("/api/v1/telemetry/latest")
    assert r.status_code == 401
    # static UI files are reachable so the login page can load
    assert remote(env).get("/index.html").status_code == 200


def test_login_roles_and_rate_limit(env, tmp_path):
    enable_lan(tmp_path)
    lc = local(env)
    add_user(lc, "ola", "viewer")
    add_user(lc, "jan", "operator")
    add_user(lc, "boss", "admin")
    assert "correct horse" not in (tmp_path / "users.json").read_text()

    c = remote(env)
    r = c.post("/api/v1/auth/login", json={"username": "ola", "password": "nope"})
    assert r.status_code == 401
    r = c.post("/api/v1/auth/login",
               json={"username": "ola", "password": "correct horse battery"})
    assert r.status_code == 200 and r.json()["role"] == "viewer"
    assert "secure" in r.headers["set-cookie"].lower()
    assert c.get("/api/v1/telemetry/latest").status_code == 200
    assert c.get("/api/v1/auth/status").json()["role"] == "viewer"
    assert c.get("/api/v1/ai/conversations").status_code == 200
    assert c.post("/api/v1/ai/chat", json={
        "messages": [{"role": "user", "content": "x"}]}).status_code == 403
    assert c.get("/api/v1/vault").status_code == 403
    assert c.get("/api/v1/users").status_code == 403

    op = remote(env)
    op.post("/api/v1/auth/login",
            json={"username": "jan", "password": "correct horse battery"})
    assert op.post("/api/v1/ai/conversations", json={}).status_code in (201, 422)
    assert op.put("/api/v1/security/policies", json={}).status_code == 403
    assert op.get("/api/v1/vault").status_code == 403

    adm = remote(env)
    adm.post("/api/v1/auth/login",
             json={"username": "boss", "password": "correct horse battery"})
    assert adm.get("/api/v1/vault").status_code == 200
    # LAN settings can only be changed on the Mac itself
    assert adm.put("/api/v1/security/lan",
                   json={"enabled": False}).status_code == 403

    # changing the password logs the user out everywhere
    lc.put("/api/v1/users/ola", headers=HEADERS,
           json={"password": "another long password"})
    assert c.get("/api/v1/telemetry/latest").status_code == 401

    # 5 wrong passwords lock the account (not the address) for 15 minutes
    bad = remote(env)
    for _ in range(5):
        assert bad.post("/api/v1/auth/login", json={"username": "jan", "password": "wrong"}).status_code == 401
    r = bad.post("/api/v1/auth/login", json={"username": "jan", "password": "correct horse battery"})
    assert r.status_code == 429 and "15 min" in r.json()["detail"]
    assert bad.post("/api/v1/auth/login", json={
        "username": "boss", "password": "correct horse battery"}).status_code == 200
    events = [e["event"] for e in audit_log.read()]
    assert "login.failure" in events and "login.success" in events


def test_cross_origin_rejected(env, tmp_path):
    enable_lan(tmp_path)
    c = remote(env)
    r = c.post("/api/v1/auth/login", headers={"Origin": "https://evil.example"},
               json={"username": "a", "password": "b"})
    assert r.status_code == 403


def test_enable_lan_needs_admin_user(env, tmp_path, monkeypatch):
    lc = local(env)
    r = lc.put("/api/v1/security/lan", headers=HEADERS, json={"enabled": True})
    assert r.status_code == 409
    add_user(lc, "boss", "admin")
    made = []
    monkeypatch.setattr(lan, "generate_certificate", lambda hosts: made.append(hosts))
    r = lc.put("/api/v1/security/lan", headers=HEADERS, json={"enabled": True})
    assert r.status_code == 200, r.text
    assert made == [["mymac.local", "192.168.1.10"]]
    assert lan.settings()["enabled"]


@pytest.mark.skipif(not shutil.which("openssl"), reason="openssl missing")
def test_generate_certificate(env, tmp_path):
    import subprocess
    lan.generate_certificate(["mymac.local", "192.168.1.10"])
    crt, key, ca = lan.cert_files()
    assert oct(key.stat().st_mode & 0o777) == "0o600"
    text = subprocess.run(["openssl", "x509", "-in", str(crt), "-noout", "-text"],
                          capture_output=True, text=True).stdout
    assert "DNS:mymac.local" in text and "IP Address:192.168.1.10" in text
    assert "TLS Web Server Authentication" in text
    v = subprocess.run(["openssl", "verify", "-CAfile", str(ca), str(crt)],
                       capture_output=True, text=True)
    assert v.returncode == 0, v.stderr
