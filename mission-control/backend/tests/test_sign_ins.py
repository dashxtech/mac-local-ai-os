"""Sign-in log: who signed in remotely, from where, for how long; lockout; ending a session."""
import time

import pytest
from fastapi.testclient import TestClient

from tests.test_gateway_persistence import HEADERS  # noqa: F401
from tests.test_users_lan import add_user, enable_lan, env, local, remote  # noqa: F401
from tests.test_remote_access import APP_HOST, PROXY, app, tunnel  # noqa: F401
from app.services import auth, remote_access, sessions

PW = "correct horse battery"


@pytest.fixture
def signins(app, monkeypatch):  # noqa: F811
    app.include_router(remote_access.signins)
    sent = []
    monkeypatch.setattr(auth, "_notify", lambda title, body, level: sent.append((title, body, level)))
    app.state.sent = sent
    return app


def test_dashx_sign_in_is_logged_with_sso_identity(signins):
    lc = local(signins)
    add_user(lc, "marek", "admin")
    c = tunnel(signins)
    hdr = {**PROXY, "x-dashx-user": "marek@example.com", "x-dashx-mfa": "true", "user-agent": "Mozilla/5.0 Test"}
    assert c.post("/api/v1/auth/login", headers=hdr, json={"username": "marek", "password": PW}).status_code == 200
    log = lc.get("/api/v1/security/sign-ins", headers=HEADERS).json()
    s = log["active"][0]
    assert s["user"] == "marek" and s["via"] == "DashX" and s["ip"] == "203.0.113.7"
    assert s["dashx_user"] == "marek@example.com" and s["dashx_mfa"] is True
    assert s["host"] == APP_HOST and s["agent"] == "Mozilla/5.0 Test" and s["duration_s"] >= 0
    assert signins.state.sent and "Remote sign-in: marek (marek@example.com)" in signins.state.sent[0][0]
    # the remote admin sees their own session marked
    mine = c.get("/api/v1/security/sign-ins", headers=PROXY).json()
    assert mine["active"][0]["current"] is True


def test_lan_client_cannot_fake_dashx_headers(signins, tmp_path):
    lc = local(signins)
    add_user(lc, "marek", "admin")
    enable_lan(tmp_path)
    c = remote(signins)
    r = c.post("/api/v1/auth/login", json={"username": "marek", "password": PW},
               headers={"x-dashx-user": "ceo@example.com", "x-dashx-mfa": "true"})
    assert r.status_code == 200, r.text
    s = lc.get("/api/v1/security/sign-ins", headers=HEADERS).json()["active"][0]
    assert s["via"] == "LAN" and s["dashx_user"] is None and s["dashx_mfa"] is None


def test_end_session_and_logout(signins):
    lc = local(signins)
    add_user(lc, "marek", "admin")
    c = tunnel(signins)
    c.post("/api/v1/auth/login", headers=PROXY, json={"username": "marek", "password": PW})
    assert c.get("/api/v1/telemetry/latest", headers=PROXY).status_code == 200
    sid = lc.get("/api/v1/security/sign-ins", headers=HEADERS).json()["active"][0]["id"]
    out = lc.post(f"/api/v1/security/sign-ins/{sid}/end", headers=HEADERS).json()
    assert not out["active"] and out["history"][0]["end_reason"] == "ended by an admin"
    assert c.get("/api/v1/telemetry/latest", headers=PROXY).status_code == 401
    assert lc.post(f"/api/v1/security/sign-ins/{sid}/end", headers=HEADERS).status_code == 404
    # a normal sign out is logged too
    c2 = tunnel(signins)
    c2.post("/api/v1/auth/login", headers=PROXY, json={"username": "marek", "password": PW})
    c2.post("/api/v1/auth/logout", headers=PROXY)
    hist = lc.get("/api/v1/security/sign-ins", headers=HEADERS).json()["history"]
    assert {h["end_reason"] for h in hist} == {"ended by an admin", "signed out"}


def test_lockout_and_unlock(signins):
    lc = local(signins)
    add_user(lc, "marek", "admin")
    c = tunnel(signins)
    for _ in range(sessions.MAX_FAILS):
        assert c.post("/api/v1/auth/login", headers=PROXY, json={"username": "marek", "password": "nope"}).status_code == 401
    assert c.post("/api/v1/auth/login", headers=PROXY, json={"username": "marek", "password": PW}).status_code == 429
    log = lc.get("/api/v1/security/sign-ins", headers=HEADERS).json()
    assert log["locked"][0]["user"] == "marek" and len(log["failures"]) == sessions.MAX_FAILS + 1
    assert log["failures"][0]["reason"] == "account locked" and log["failures"][1]["ip"] == "203.0.113.7"
    assert any("locked" in t for t, _, _ in signins.state.sent)
    out = lc.post("/api/v1/security/sign-ins/unlock", headers=HEADERS, json={"user": "marek"}).json()
    assert out["locked"] == []
    assert c.post("/api/v1/auth/login", headers=PROXY, json={"username": "marek", "password": PW}).status_code == 200


def test_lock_expires_and_retention(monkeypatch):
    info = {"via": "DashX", "host": APP_HOST, "ip": "203.0.113.7", "agent": "", "dashx_user": None, "dashx_mfa": None}
    for _ in range(5):
        sessions.record_failure("ola", info)
    assert sessions.locked_until("ola")
    later = time.time() + sessions.LOCK_MINUTES * 60 + 1
    assert sessions.locked_until("ola", now=later) == 0
    sid = sessions.start("ola", info, int(time.time()) + 3600)
    data = sessions._load()
    data["sessions"][sid]["login_at"] = data["sessions"][sid]["last_seen"] = time.time() - 91 * 86400
    data["sessions"][sid]["ended_at"] = time.time() - 91 * 86400
    data["failures"][0]["at"] = time.time() - 91 * 86400
    sessions._save()
    sessions.reset()
    data = sessions._load()
    assert sid not in data["sessions"] and len(data["failures"]) == 4


def test_old_cookies_without_session_id_still_work():
    from app.services import users
    users_data = {"ola": {"role": "viewer", "version": 1}}
    import app.services.users as u
    orig = u.load
    u.load = lambda: users_data
    try:
        value, _ = users.make_cookie("ola", users_data["ola"])
        assert users.principal_from_cookie(value)["sid"] is None
    finally:
        u.load = orig
