"""Remote access (DashX / Tailscale / LAN only): proxied requests are remote, need login."""
import json

import pytest
from fastapi.testclient import TestClient

from tests.test_gateway_persistence import HEADERS  # noqa: F401
from tests.test_users_lan import add_user, env, local  # noqa: F401
from app.services import remote_access

APP_HOST = "acme-app-laios.access.eu.dashxtech.com"
PROXY = {"host": APP_HOST, "x-forwarded-for": "203.0.113.7", "x-forwarded-proto": "https"}


@pytest.fixture
def app(env, monkeypatch, tmp_path):  # noqa: F811
    env.include_router(remote_access.router)
    monkeypatch.setattr(remote_access, "FETCH", lambda url: (_ for _ in ()).throw(OSError("down")))
    monkeypatch.setattr(remote_access, "RUN", lambda *a, **k: (_ for _ in ()).throw(OSError("none")))
    monkeypatch.setattr(remote_access, "SEEN", {"host": None, "at": None, "blocked": 0, "untrusted_proxy": None})
    monkeypatch.setattr(remote_access, "USAGE", {"value": None, "loaded": True, "saved_at": 0.0})
    monkeypatch.setattr(remote_access, "_usage_path", lambda: tmp_path / "dashx-usage.json")
    return env


def tunnel(app):
    """What a DashX connector looks like: it connects from 127.0.0.1."""
    return TestClient(app, base_url=f"https://{APP_HOST}", client=("127.0.0.1", 50001))


def test_proxied_loopback_request_is_not_trusted_as_the_mac(app):
    c = tunnel(app)
    # Admin key or not: a proxied request needs a user login.
    assert c.get("/api/v1/telemetry/latest", headers={**HEADERS, **PROXY}).status_code == 401
    # Even with a loopback Host but proxy headers.
    r = c.get("/api/v1/telemetry/latest",
              headers={**HEADERS, "host": "127.0.0.1:8090", "x-forwarded-for": "203.0.113.7"})
    assert r.status_code in (401, 403)
    # The page itself loads, so the login screen can show.
    assert c.get("/index.html", headers=PROXY).status_code == 200
    assert remote_access.SEEN["host"] == APP_HOST


def test_plain_local_requests_still_work(app):
    c = local(app)
    assert c.get("/api/v1/telemetry/latest", headers=HEADERS).status_code == 200


def test_login_through_tunnel(app):
    add_user(local(app), "marek", "admin")
    c = tunnel(app)
    r = c.post("/api/v1/auth/login", headers=PROXY,
               json={"username": "marek", "password": "correct horse battery"})
    assert r.status_code == 200, r.text
    assert "secure" in r.headers["set-cookie"].lower()
    assert c.get("/api/v1/telemetry/latest", headers=PROXY).status_code == 200


def test_lan_only_mode_blocks_tunnel(app, tmp_path):
    add_user(local(app), "marek", "admin")
    r = local(app).put("/api/v1/security/remote-access", headers=HEADERS, json={"mode": "lan"})
    assert r.status_code == 200, r.text
    c = tunnel(app)
    r = c.post("/api/v1/auth/login", headers=PROXY,
               json={"username": "marek", "password": "correct horse battery"})
    assert r.status_code == 403
    assert "turned off" in r.json()["detail"]


def test_app_url_limits_hosts(app):
    add_user(local(app), "marek", "admin")
    r = local(app).put("/api/v1/security/remote-access", headers=HEADERS,
                       json={"mode": "dashx", "app_url": f"https://{APP_HOST}/"})
    assert r.status_code == 200
    assert r.json()["app_url"] == f"https://{APP_HOST}/"
    other = {**PROXY, "host": "evil.example.com"}
    r = tunnel(app).post("/api/v1/auth/login", headers=other,
                         json={"username": "marek", "password": "correct horse battery"})
    assert r.status_code == 403
    bad = local(app).put("/api/v1/security/remote-access", headers=HEADERS,
                         json={"mode": "dashx", "app_url": "http://plain.example.com"})
    assert bad.status_code == 422


def test_marker_header_cannot_be_forged(app):
    from tests.test_users_lan import enable_lan, remote
    c = remote(app)
    r = c.get("/api/v1/telemetry/latest", headers={remote_access.MARKER: "1"})
    assert r.status_code == 403  # LAN off: still blocked


def test_settings_only_from_the_mac(app):
    r = tunnel(app).put("/api/v1/security/remote-access", headers={**HEADERS, **PROXY},
                        json={"mode": "lan"})
    assert r.status_code in (401, 403)


def test_overview_reports_dashx_agent(app, monkeypatch):
    monkeypatch.setattr(remote_access, "FETCH", lambda url: {
        "version": "2.4.1", "server_url": "eu.dashxtech.com", "connected": True,
        "hostname": "studio", "started_at": "2026-12-17 10:00:00", "logs": ["secret line"]})
    r = local(app).get("/api/v1/security/remote-access", headers=HEADERS)
    assert r.status_code == 200
    d = r.json()
    assert d["mode"] == "dashx"
    assert d["dashx"]["connected"] is True and d["dashx"]["version"] == "2.4.1"
    assert "secret line" not in json.dumps(d)
    assert d["local_only"] is True


def test_rebinding_host_refused(app):
    c = TestClient(app, base_url="http://evil.example:8090", client=("127.0.0.1", 50002))
    r = c.post("/api/v1/auth/login", json={"username": "a", "password": "b"})
    assert r.status_code == 403


def test_is_proxied():
    assert not remote_access.is_proxied({"host": "127.0.0.1:8090"})
    assert not remote_access.is_proxied({"host": "localhost:5173"})
    assert not remote_access.is_proxied({"host": "[::1]:8090"})
    assert remote_access.is_proxied({"host": "studio.tail1234.ts.net"})
    assert remote_access.is_proxied({"host": "127.0.0.1:8090", "forwarded": "for=1.2.3.4"})


ORIGIN = {"origin": "http://127.0.0.1:8090"}


def test_tunnel_installed_makes_this_mac_sign_in(app, monkeypatch):
    c = local(app)
    # no tunnel: automatic local sign-in as before
    assert c.post("/api/v1/auth/session", headers=ORIGIN).status_code == 200
    assert c.get("/api/v1/auth/status").json()["authenticated"] is True
    monkeypatch.setattr(remote_access, "tunnel_installed", lambda mode: mode == "dashx")
    remote_access._STRICT["value"] = None
    # DashX agent installed but no admin account yet: not switched on (no lock-out), card warns
    st = remote_access.password_on_mac()
    assert st == {"on": False, "wanted": True, "reason": "the DashX agent is installed on this Mac"}
    add_user(c, "marek", "admin")
    remote_access._STRICT["value"] = None
    # the old automatic session no longer counts, and no new one is handed out
    fresh = local(app)
    assert fresh.post("/api/v1/auth/session", headers=ORIGIN).status_code == 403
    s = c.get("/api/v1/auth/status").json()
    assert s["authenticated"] is False and s["password_required"] is True
    # a DashX visitor (127.0.0.1, Host rewritten, no X-Forwarded-*) gets nothing without a password
    assert fresh.get("/api/v1/security/policies").status_code == 401
    # scripts with the admin key keep working
    assert fresh.get("/api/v1/security/policies", headers=HEADERS).status_code == 200
    # signing in with a password works
    r = fresh.post("/api/v1/auth/login", json={"username": "marek", "password": "correct horse battery"})
    assert r.status_code == 200
    assert fresh.get("/api/v1/security/policies").status_code == 200


def test_always_login_switch(app):
    c = local(app)
    add_user(c, "marek", "admin")
    r = c.put("/api/v1/security/remote-access", headers=HEADERS, json={"mode": "lan", "always_login": True})
    assert r.status_code == 200 and r.json()["password_on_mac"]["on"] is True
    assert local(app).post("/api/v1/auth/session", headers=ORIGIN).status_code == 403


def test_connector_on_another_device(app):
    c = local(app)
    add_user(c, "marek", "admin")
    conn = TestClient(app, base_url=f"https://{APP_HOST}", client=("192.168.1.50", 40000))
    # not saved yet: an ordinary LAN client, LAN access is off -> refused, headers not believed
    assert conn.get("/api/v1/security/policies", headers=PROXY).status_code == 403
    r = c.put("/api/v1/security/remote-access", headers=HEADERS,
              json={"mode": "dashx", "connector_ips": ["192.168.1.50"]})
    assert r.status_code == 200 and r.json()["connector_ips"] == ["192.168.1.50"]
    assert conn.get("/api/v1/security/policies", headers=PROXY).status_code == 401
    r = conn.post("/api/v1/auth/login", headers=PROXY, json={"username": "marek", "password": "correct horse battery"})
    assert r.status_code == 200, r.text
    assert conn.get("/api/v1/security/policies", headers=PROXY).status_code == 200
    # another LAN device sending the same headers is not trusted
    other = TestClient(app, base_url=f"https://{APP_HOST}", client=("192.168.1.51", 40000))
    assert other.get("/api/v1/security/policies", headers=PROXY).status_code == 403
    bad = c.put("/api/v1/security/remote-access", headers=HEADERS, json={"mode": "dashx", "connector_ips": ["127.0.0.1"]})
    assert bad.status_code == 422


def test_internal_origin_from_dashx_is_accepted(app):
    add_user(local(app), "marek", "admin")
    c = tunnel(app)
    hdr = {**PROXY, "host": "127.0.0.1:8090", "x-forwarded-host": APP_HOST}
    assert c.post("/api/v1/auth/login", headers=hdr, json={"username": "marek", "password": "correct horse battery"}).status_code == 200
    # HTTP: Origin must be https:// + X-Forwarded-Host, never the internal Host
    assert c.get("/api/v1/security/policies", headers={**hdr, "origin": f"https://{APP_HOST}"}).status_code == 200
    assert c.get("/api/v1/security/policies", headers={**hdr, "origin": "http://127.0.0.1:8090"}).status_code == 403
    assert c.get("/api/v1/security/policies", headers={**hdr, "origin": "https://evil.example"}).status_code == 403
    # WebSocket: DashX rewrites Origin to the internal address
    ws = {**hdr, "origin": "https://192.168.7.55:8443", "host": "192.168.7.55:8443"}
    assert remote_access.remote_principal(ws, websocket=True)[1] is None
    assert remote_access.remote_principal(ws, websocket=False)[1] == (403, "Invalid origin")


def test_lan_only_from_connector(app, tmp_path):
    c = local(app)
    add_user(c, "marek", "admin")
    r = c.put("/api/v1/security/remote-access", headers=HEADERS,
              json={"mode": "dashx", "connector_ips": ["192.168.1.50"], "connector_only": True})
    assert r.json()["connector_only"] is True
    other = TestClient(app, base_url="https://mymac.local:8443", client=("192.168.1.51", 40000))
    r = other.get("/api/v1/security/policies")
    assert r.status_code == 403 and "connector" in r.json()["detail"]
    # without a connector address the switch does nothing
    r = c.put("/api/v1/security/remote-access", headers=HEADERS, json={"mode": "dashx", "connector_only": True})
    assert r.json()["connector_only"] is False


def test_page_files_load_with_public_origin(app):
    """Vite loads scripts and styles with crossorigin: the browser sends Origin, no session yet."""
    add_user(local(app), "marek", "admin")
    c = local(app)
    c.put("/api/v1/security/remote-access", headers=HEADERS, json={"mode": "dashx", "connector_ips": ["192.168.7.20"]})
    conn = TestClient(app, base_url="https://192.168.7.55:8443", client=("192.168.7.20", 40000))
    hdr = {"host": "192.168.7.55:8443", "x-forwarded-host": APP_HOST, "x-forwarded-for": "203.0.113.7",
           "x-forwarded-proto": "https", "origin": f"https://{APP_HOST}"}
    assert conn.get("/index.html", headers=hdr).status_code == 200
    # the API still needs a login, and the login works with the public Origin
    assert conn.get("/api/v1/security/policies", headers=hdr).status_code == 401
    r = conn.post("/api/v1/auth/login", headers=hdr, json={"username": "marek", "password": "correct horse battery"})
    assert r.status_code == 200, r.text
    assert conn.get("/api/v1/security/policies", headers=hdr).status_code == 200
    # a page file with a foreign Origin from an ordinary LAN client is fine too (no session involved)
    other = TestClient(app, base_url="https://192.168.7.55:8443", client=("192.168.7.21", 40000))
    r = other.post("/api/v1/auth/login", headers=hdr, json={"username": "marek", "password": "correct horse battery"})
    assert r.status_code == 403 and "192.168.7.21" in r.json()["detail"]
    assert remote_access.SEEN["untrusted_proxy"] == "192.168.7.21"


def test_trusted_connector_gets_the_real_reason(app):
    """A saved connector is never told it is an untrusted proxy; IPv4-mapped addresses match too."""
    add_user(local(app), "marek", "admin")
    local(app).put("/api/v1/security/remote-access", headers=HEADERS,
                   json={"mode": "dashx", "connector_ips": ["192.168.7.52"], "connector_only": True})
    assert remote_access.trusted_connector("::ffff:192.168.7.52")
    assert not remote_access.lan_blocked("::ffff:192.168.7.52")
    conn = TestClient(app, base_url="https://192.168.7.55:8443", client=("192.168.7.52", 40000))
    hdr = {"host": "192.168.7.55:8443", "x-forwarded-host": "other.example.com", "x-forwarded-for": "203.0.113.7",
           "x-forwarded-proto": "https"}
    r = conn.get("/api/v1/security/policies", headers=hdr)
    assert r.status_code == 403 and "Unknown address other.example.com" in r.json()["detail"]
    assert "proxy at" not in r.json()["detail"]


def test_connector_may_forward_the_macs_own_lan_address(app, monkeypatch):
    """DashX on another device sends Host = the Mac's LAN address it was published with."""
    from app.services import lan
    monkeypatch.setattr(lan, "detect_hosts", lambda: ["mymac.local", "192.168.7.55"])
    monkeypatch.setattr(remote_access, "_DETECTED", {"at": 0.0, "hosts": []})
    add_user(local(app), "marek", "admin")
    local(app).put("/api/v1/security/remote-access", headers=HEADERS,
                   json={"mode": "dashx", "connector_ips": ["192.168.7.52"], "connector_only": True,
                         "app_url": "https://mac.example.com"})
    conn = TestClient(app, base_url="https://192.168.7.55:8443", client=("192.168.7.52", 40000))
    base = {"host": "192.168.7.55:8443", "x-forwarded-for": "203.0.113.7", "x-forwarded-proto": "https"}
    login = {"username": "marek", "password": "correct horse battery"}
    for hdr in (base, {**base, "x-forwarded-host": "mac.example.com", "origin": "https://mac.example.com"},
                {**base, "origin": "https://192.168.7.55:8443"}):
        r = conn.post("/api/v1/auth/login", headers=hdr, json=login)
        assert r.status_code == 200, (hdr, r.text)
    # Still a password login: no cookie, no access.
    fresh = TestClient(app, base_url="https://192.168.7.55:8443", client=("192.168.7.52", 40000))
    assert fresh.get("/api/v1/security/policies", headers=base).status_code == 401
    # A foreign public name is still refused, and nobody can fake the connector flag.
    r = conn.get("/api/v1/security/policies", headers={**base, "x-forwarded-host": "evil.example"})
    assert r.status_code == 403
    other = TestClient(app, base_url="https://192.168.7.55:8443", client=("192.168.7.99", 40000))
    r = other.post("/api/v1/auth/login", json=login,
                   headers={**base, "x-laios-via-connector": "1", "x-laios-remote": "1"})
    assert r.status_code == 403


def test_visit_shows_visitor_ip_and_public_name(app, monkeypatch):
    """Connector forwards Host = Mac LAN IP: sign-ins show the visitor's IP and the saved DashX name."""
    from app.services import lan
    monkeypatch.setattr(lan, "detect_hosts", lambda: ["192.168.7.55"])
    monkeypatch.setattr(remote_access, "_DETECTED", {"at": 0.0, "hosts": []})
    local(app).put("/api/v1/security/remote-access", headers=HEADERS,
                   json={"mode": "dashx", "connector_ips": ["192.168.7.52"],
                         "app_url": "https://mac.access.us.dashxtech.com"})
    h = {"host": "192.168.7.55:8443"}
    assert remote_access.display_host(h) == "mac.access.us.dashxtech.com"
    assert remote_access.forwarded_ip({**h, "x-forwarded-for": "10.0.0.9, 93.184.216.34"}) == "93.184.216.34"
    assert remote_access.forwarded_ip({**h, "forwarded": 'for="[2001:db8::1]:443";proto=https'}) == "2001:db8::1"
    assert remote_access.forwarded_ip({**h, "x-real-ip": "198.51.100.4:5555"}) == "198.51.100.4"
    assert remote_access.forwarded_ip({**h, "x-forwarded-for": "::ffff:192.168.1.20"}) == "192.168.1.20"
    assert remote_access.forwarded_ip(h) == "remote"


def test_parse_dashx_usage_header():
    v = remote_access.parse_usage("used=2254857830; limit=5368709120; resets=2027-01-01T00:00:00Z")
    assert v == {"used": 2254857830, "limit": 5368709120, "resets": "2027-01-01T00:00:00Z"}
    assert remote_access.parse_usage("used=1;limit=10;resets=2027-02-01T01:00:00+01:00")["resets"] == "2027-02-01T00:00:00Z"
    for bad in ("", "used=x; limit=5; resets=2027-01-01T00:00:00Z", "used=1; limit=0; resets=2027-01-01T00:00:00Z",
                "used=1; limit=5", "used=-1; limit=5; resets=2027-01-01T00:00:00Z", "x" * 400):
        assert remote_access.parse_usage(bad) is None


def test_dashx_usage_shown_only_from_the_tunnel(app, tmp_path, monkeypatch):
    monkeypatch.setattr(remote_access, "_usage_path", lambda: tmp_path / "dashx-usage.json")
    future = "2099-01-01T00:00:00Z"
    header = {"x-dashx-usage": f"used=4400000000; limit=5368709120; resets={future}"}
    # Sent straight to the Mac (no tunnel): ignored.
    local(app).get("/api/v1/health", headers={**HEADERS, **header})
    assert local(app).get("/api/v1/security/remote-access", headers=HEADERS).json()["usage"] is None
    # Through the tunnel: remembered and shown, with the 80% warning.
    tunnel(app).get("/api/v1/health", headers={**PROXY, **header})
    u = local(app).get("/api/v1/security/remote-access", headers=HEADERS).json()["usage"]
    assert u["used"] == 4400000000 and u["limit"] == 5368709120 and u["resets"] == future
    assert u["warn"] is True and u["over"] is False
    assert json.loads((tmp_path / "dashx-usage.json").read_text())["used"] == 4400000000
    # Survives a restart.
    monkeypatch.setattr(remote_access, "USAGE", {"value": None, "loaded": False, "saved_at": 0.0})
    assert remote_access.usage()["used"] == 4400000000
    # Paid plan: the broker stops sending it, so the counter disappears.
    tunnel(app).get("/api/v1/health", headers=PROXY)
    assert remote_access.usage() is None
    # An old reset date is not shown.
    remote_access.note_usage({"x-dashx-usage": "used=1; limit=10; resets=2020-01-01T00:00:00Z"})
    assert remote_access.usage() is None


def test_second_dashx_organization_and_extra_addresses(app):
    """Testing another DashX organization: its address works next to the saved one;
    names outside dashxtech.com work once added to the extra addresses."""
    add_user(local(app), "marek", "admin")
    local(app).put("/api/v1/security/remote-access", headers=HEADERS,
                   json={"mode": "dashx", "app_url": f"https://{APP_HOST}", "hosts": ["ai.example.com"]})
    login = {"username": "marek", "password": "correct horse battery"}
    for host in ("other-app-laios.access.us.dashxtech.com", "ai.example.com"):
        r = tunnel(app).post("/api/v1/auth/login", headers={**PROXY, "host": host}, json=login)
        assert r.status_code == 200, (host, r.text)
    r = tunnel(app).post("/api/v1/auth/login", headers={**PROXY, "host": "evil.example.com"}, json=login)
    assert r.status_code == 403


def test_one_choice_sets_tunnel_and_local_network(app):
    c = local(app)
    url = "/api/v1/security/remote-access"
    choose = lambda choice, **kw: c.put(url + "/choice", headers=HEADERS, json={"choice": choice, **kw})  # noqa: E731
    assert choose("both").status_code == 409  # the network needs a password login first
    add_user(c, "marek", "admin")
    c.put(url, headers=HEADERS, json={"mode": "dashx", "app_url": f"https://{APP_HOST}", "connector_ips": ["192.168.1.50"]})
    seen = {}
    for choice in ("both", "tunnel", "lan", "none"):
        r = choose(choice).json()
        assert r["choice"] == choice and r["app_url"] == f"https://{APP_HOST}" and r["connector_ips"] == ["192.168.1.50"]
        seen[choice] = (r["mode"], r["lan"]["enabled"], r["connector_only"])
    assert seen == {"both": ("dashx", True, False), "tunnel": ("dashx", True, True),
                    "lan": ("lan", True, False), "none": ("lan", False, False)}
    assert choose("both", tunnel="tailscale").json()["mode"] == "tailscale"
    # removing the only connector closes the network, it never opens it to everybody
    choose("tunnel", tunnel="dashx")
    r = c.put(url, headers=HEADERS, json={"mode": "dashx", "connector_ips": [], "connector_only": True}).json()
    assert r["choice"] == "tunnel" and r["lan"]["enabled"] is False


def test_nodes_keep_their_channel_with_connector_only(app, monkeypatch, tmp_path):
    from app.monitoring import api, nodes
    monkeypatch.setattr(nodes, "NODES_FILE", tmp_path / "nodes.json")
    app.include_router(api.node_agent_router)
    c = local(app)
    add_user(c, "marek", "admin")
    c.put("/api/v1/security/remote-access", headers=HEADERS, json={"mode": "dashx", "connector_ips": ["192.168.1.50"]})
    assert c.put("/api/v1/security/remote-access/choice", headers=HEADERS, json={"choice": "tunnel"}).status_code == 200
    from app.services import lan
    lan.write_settings({"enabled": True, "port": 8443, "hosts": ["192.168.1.10"]})
    node = TestClient(app, base_url="https://192.168.1.10:8443", client=("192.168.1.77", 40000))
    base = "/api/v1/node-agent"
    assert node.get(base + "/script").status_code == 403  # nobody is adding a node now
    code = nodes.new_code()[0]
    assert node.get(base + "/script").status_code == 200
    token = node.post(base + "/register", json={"code": code, "name": "ucs"}).json()["token"]
    assert node.get(base + "/script").status_code == 403  # code used
    auth = {"Authorization": f"Bearer {token}"}
    assert node.post(base + "/heartbeat", json={}, headers=auth).status_code == 200
    assert node.post(base + "/heartbeat", json={}, headers={"Authorization": "Bearer no"}).status_code == 401
    # the token opens nothing else, and neither does the page itself
    assert node.get("/api/v1/security/policies", headers=auth).status_code == 403
    assert node.get("/").status_code == 403
