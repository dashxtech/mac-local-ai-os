"""App Catalog: catalog file, install (token, folder, sign-in), access modes and removal."""
import json
import time
from urllib.parse import parse_qs, urlparse

import httpx
import pytest

from tests.test_gateway_persistence import HEADERS, client, fake  # noqa: F401
from app.agents import tools
from app.integrations import catalog, catalog_api, mcp, mcp_oauth
from app.services import vault

REAL_CATALOG = catalog.FILE


class FakeRemote:
    """A remote MCP server plus its OAuth authorization server."""

    def __init__(self):
        self.seen_auth = []
        self.valid = {"Bearer good-key", "Bearer access-1", "Bearer access-2"}
        self.registered = []
        self.token_forms = []
        self.next_access = "access-1"

    def handler(self, request: httpx.Request):
        url = str(request.url)
        if url.startswith("https://mcp.example.com/mcp") and request.method == "POST":
            auth = request.headers.get("authorization", "")
            self.seen_auth.append(auth)
            if auth not in self.valid:
                return httpx.Response(401, headers={"www-authenticate":
                    'Bearer resource_metadata="https://mcp.example.com/.well-known/oauth-protected-resource/mcp"'})
            msg = json.loads(request.content)
            if "id" not in msg:
                return httpx.Response(202)
            if msg["method"] == "initialize":
                result = {"protocolVersion": "2025-06-18", "capabilities": {}, "serverInfo": {"name": "remote", "version": "9"}}
            elif msg["method"] == "tools/list":
                result = {"tools": [
                    {"name": "search", "description": "Find", "inputSchema": {"type": "object"}, "annotations": {"readOnlyHint": True}},
                    {"name": "create", "description": "Make", "inputSchema": {"type": "object"}}]}
            else:
                result = {"content": [{"type": "text", "text": "done"}]}
            return httpx.Response(200, json={"jsonrpc": "2.0", "id": msg["id"], "result": result})
        if url == "https://mcp.example.com/.well-known/oauth-protected-resource/mcp":
            return httpx.Response(200, json={"resource": "https://mcp.example.com/mcp",
                                             "authorization_servers": ["https://auth.example.com"],
                                             "scopes_supported": ["read", "write"]})
        if url == "https://auth.example.com/.well-known/oauth-authorization-server":
            return httpx.Response(200, json={"issuer": "https://auth.example.com",
                                             "authorization_endpoint": "https://auth.example.com/authorize",
                                             "token_endpoint": "https://auth.example.com/token",
                                             "registration_endpoint": "https://auth.example.com/register"})
        if url == "https://auth.example.com/register":
            self.registered.append(json.loads(request.content))
            return httpx.Response(201, json={"client_id": "client-123"})
        if url == "https://auth.example.com/token":
            form = parse_qs(request.content.decode())
            self.token_forms.append(form)
            return httpx.Response(200, json={"access_token": self.next_access, "refresh_token": "refresh-1",
                                             "expires_in": 3600, "token_type": "Bearer"})
        return httpx.Response(404)


TEST_CATALOG = {
    "categories": ["Coding", "Documents"],
    "apps": [
        {"id": "remote", "name": "Remote App", "category": "Coding", "summary": "x", "methods": [
            {"id": "oauth", "label": "Sign in", "transport": "http", "url": "https://mcp.example.com/mcp", "auth": "oauth"},
            {"id": "token", "label": "Key", "transport": "http", "url": "https://mcp.example.com/mcp", "auth": "token",
             "secret_label": "API key"},
            {"id": "own", "label": "Own client", "transport": "http", "url": "https://mcp.example.com/mcp",
             "auth": "oauth_client", "client_group": "example", "scopes": ["only-this"], "auth_params": {"prompt": "consent"}}]},
        {"id": "folder", "name": "Folder", "category": "Documents", "summary": "x", "methods": [
            {"id": "none", "label": "Pick", "transport": "stdio", "command": "npx",
             "args": ["-y", "@modelcontextprotocol/server-filesystem", "{folder}"], "auth": "none",
             "inputs": [{"key": "folder", "label": "Folder", "kind": "folder"}], "requires": ["node"]}]},
    ]}


@pytest.fixture
def remote(tmp_path, monkeypatch):
    monkeypatch.setenv("LOCAL_AI_VAULT_DIR", str(tmp_path / "vault"))
    monkeypatch.setattr(vault, "META_FILE", tmp_path / "vault.json")
    monkeypatch.setattr(mcp, "FILE", tmp_path / "mcp.json")
    fake_remote = FakeRemote()
    t = httpx.MockTransport(fake_remote.handler)
    monkeypatch.setattr(mcp, "http_transport", t)
    monkeypatch.setattr(mcp_oauth, "transport", t)
    path = tmp_path / "catalog.json"
    path.write_text(json.dumps(TEST_CATALOG))
    monkeypatch.setattr(catalog, "FILE", path)
    catalog.load.cache_clear()
    monkeypatch.setattr(catalog, "missing_requirements", lambda m: [])
    yield fake_remote
    catalog.load.cache_clear()


@pytest.fixture
def c(client, remote):  # noqa: F811
    client.app.include_router(catalog_api.router)
    client.app.include_router(catalog_api.callback_router)
    return client


def test_shipped_catalog_is_valid():
    catalog.load.cache_clear()
    data = catalog.load()
    assert len(data["apps"]) >= 50
    for cat in data["categories"]:
        assert any(a["category"] == cat for a in data["apps"]), cat
    text = json.dumps(data)
    assert "/Users/" not in text
    for a in data["apps"]:
        for m in a["methods"]:
            if m.get("transport") == "http" and "{" not in m["url"]:
                assert m["url"].startswith("https://") or m["url"].startswith("http://127.0.0.1"), a["id"]


def test_bad_catalog_entries_are_rejected():
    cats = ["Coding"]
    with pytest.raises(catalog.CatalogError):
        catalog._check_app({"id": "x", "name": "X", "category": "Coding", "summary": "s", "methods": [
            {"id": "a", "label": "A", "transport": "stdio", "command": "bash", "args": [], "auth": "none"}]}, cats)
    with pytest.raises(catalog.CatalogError):
        catalog._check_app({"id": "x", "name": "X", "category": "Coding", "summary": "s", "methods": [
            {"id": "a", "label": "A", "transport": "stdio", "command": "npx", "args": ["{nope}"], "auth": "none"}]}, cats)
    with pytest.raises(catalog.CatalogError):
        catalog._check_app({"id": "x", "name": "X", "category": "Other", "summary": "s", "methods": [
            {"id": "a", "label": "A", "transport": "http", "url": "https://a", "auth": "none"}]}, cats)


def test_folder_input_fills_the_command(remote, tmp_path):
    app = catalog.get("folder")
    m = catalog.method_of(app, "none")
    with pytest.raises(catalog.CatalogError, match="does not exist"):
        catalog.build(app, m, {"folder": str(tmp_path / "missing")})
    with pytest.raises(catalog.CatalogError, match="Fill in"):
        catalog.build(app, m, {})
    s = catalog.build(app, m, {"folder": str(tmp_path)})
    assert s["command"] == "npx" and s["args"][-1] == str(tmp_path.resolve())
    assert s["catalog_id"] == "folder" and s["auth"] == "none"


def test_list_shows_apps_and_redirect(c):
    r = c.get("/api/v1/app-catalog", headers=HEADERS)
    assert r.status_code == 200
    body = r.json()
    assert [a["id"] for a in body["apps"]] == ["remote", "folder"]
    assert body["redirect_uri"].startswith("http://localhost:") and body["redirect_uri"].endswith("/oauth/callback")
    assert c.get("/api/v1/app-catalog").status_code in (401, 403)


def test_token_install_read_only_access_and_remove(c, remote):
    r = c.post("/api/v1/app-catalog/remote/install", headers=HEADERS, json={"method": "token"})
    assert r.status_code == 422 and "API key" in r.json()["detail"]
    r = c.post("/api/v1/app-catalog/remote/install", headers=HEADERS,
               json={"method": "token", "secret": "good-key", "access": "read_only"})
    assert r.status_code == 201, r.text
    body = r.json()
    assert body["test"]["ok"] is True and body["server"]["tools"] == 2
    assert "good-key" not in r.text
    assert "Bearer good-key" in remote.seen_auth
    sid = body["server"]["id"]
    assert body["server"]["trusted"] == ["search"]

    agent = {"id": "a", "approval_mode": "dangerous"}
    assert tools.needs_approval(agent, "mcp_call", {"server": sid, "tool": "search"}) is False
    assert tools.needs_approval(agent, "mcp_call", {"server": sid, "tool": "create"}) is True

    r = c.put(f"/api/v1/app-catalog/installed/{sid}", headers=HEADERS, json={"access": "ask"})
    assert r.json()["trusted"] == [] and r.json()["trust_read_only"] is False
    assert tools.needs_approval(agent, "mcp_call", {"server": sid, "tool": "search"}) is True

    listed = c.get("/api/v1/app-catalog", headers=HEADERS).json()["apps"][0]["installed"]
    assert listed[0]["id"] == sid and listed[0]["has_secret"] is True

    assert c.delete(f"/api/v1/app-catalog/installed/{sid}", headers=HEADERS).json()["ok"] is True
    assert mcp.load() == [] and vault.get_secret(mcp.secret_name(sid)) is None


def test_oauth_sign_in_flow_and_refresh(c, remote):
    r = c.post("/api/v1/app-catalog/remote/install", headers=HEADERS, json={"method": "oauth"})
    assert r.status_code == 201, r.text
    body = r.json()
    sid = body["server"]["id"]
    assert body["server"]["signed_in"] is False
    url = urlparse(body["authorize_url"])
    q = parse_qs(url.query)
    assert url.netloc == "auth.example.com" and url.path == "/authorize"
    assert q["client_id"] == ["client-123"] and q["code_challenge_method"] == ["S256"]
    assert q["scope"] == ["read write"] and q["resource"] == ["https://mcp.example.com/mcp"]
    assert remote.registered[0]["redirect_uris"] == [mcp_oauth.redirect_uri()]

    # not signed in yet: the server cannot be used
    with pytest.raises(mcp.McpError, match="Not signed in"):
        import asyncio
        asyncio.run(mcp.session(mcp.get(sid), "tools/list", {}))

    bad = c.get("/api/v1/app-catalog/oauth/callback", params={"state": "forged", "code": "x"})
    assert bad.status_code == 400 and "expired" in bad.text

    ok = c.get("/api/v1/app-catalog/oauth/callback", params={"state": q["state"][0], "code": "the-code"})
    assert ok.status_code == 200 and "Connected" in ok.text
    form = remote.token_forms[0]
    assert form["code"] == ["the-code"] and form["grant_type"] == ["authorization_code"]
    assert "code_verifier" in form
    # the state is single use
    again = c.get("/api/v1/app-catalog/oauth/callback", params={"state": q["state"][0], "code": "the-code"})
    assert again.status_code == 400

    s = mcp.get(sid)
    assert len(s["tools"]) == 2 and s["last_error"] is None
    assert "Bearer access-1" in remote.seen_auth
    stored = vault.get_secret(mcp_oauth.token_name(sid))
    assert "access-1" in stored and "access-1" not in (mcp.FILE.read_text())

    # expired token: refreshed with the refresh token before the call
    tok = json.loads(stored)
    tok["expires_at"] = time.time() - 5
    vault.put_secret(mcp_oauth.token_name(sid), json.dumps(tok))
    remote.next_access = "access-2"
    import asyncio
    asyncio.run(mcp.session(mcp.get(sid), "tools/list", {}))
    assert remote.token_forms[-1]["grant_type"] == ["refresh_token"]
    assert remote.seen_auth[-1] == "Bearer access-2"

    # server revokes the token: one forced refresh, then a clear error
    remote.valid.discard("Bearer access-2")
    with pytest.raises(mcp.McpError, match="Sign in again"):
        asyncio.run(mcp.session(mcp.get(sid), "tools/list", {}))

    r = c.post(f"/api/v1/app-catalog/installed/{sid}/sign-in", headers=HEADERS)
    assert r.status_code == 200 and "auth.example.com/authorize" in r.json()["authorize_url"]

    c.delete(f"/api/v1/app-catalog/installed/{sid}", headers=HEADERS)
    assert vault.get_secret(mcp_oauth.token_name(sid)) is None


def test_own_oauth_client(c, remote):
    r = c.post("/api/v1/app-catalog/remote/install", headers=HEADERS, json={"method": "own"})
    assert r.status_code == 422 and "client ID" in r.json()["detail"]
    assert mcp.load() == []
    r = c.post("/api/v1/app-catalog/remote/install", headers=HEADERS,
               json={"method": "own", "client_id": "my-id.apps", "client_secret": "shh"})
    assert r.status_code == 201, r.text
    q = parse_qs(urlparse(r.json()["authorize_url"]).query)
    assert q["client_id"] == ["my-id.apps"] and q["scope"] == ["only-this"] and q["prompt"] == ["consent"]
    assert remote.registered == []
    ok = c.get("/api/v1/app-catalog/oauth/callback", params={"state": q["state"][0], "code": "c"})
    assert ok.status_code == 200
    assert remote.token_forms[0]["client_secret"] == ["shh"]
    # the saved client is reused for the next app of the same group
    listed = c.get("/api/v1/app-catalog", headers=HEADERS).json()["apps"][0]["methods"][2]
    assert listed["has_client"] is True and "shh" not in json.dumps(listed)


def test_callback_cancel_and_remote_only(c, remote):
    r = c.get("/api/v1/app-catalog/oauth/callback", params={"state": "s", "error": "access_denied"})
    assert r.status_code == 400 and "cancelled" in r.text


def test_missing_program_is_explained(c, remote, monkeypatch, tmp_path):
    monkeypatch.setattr(catalog, "missing_requirements", lambda m: ["Node.js (npx) is needed."])
    r = c.post("/api/v1/app-catalog/folder/install", headers=HEADERS,
               json={"method": "none", "inputs": {"folder": str(tmp_path)}})
    assert r.status_code == 422 and "Node.js" in r.json()["detail"]


def test_builtin_integrations_are_apps_once(c, tmp_path, monkeypatch):
    """Marketplace > Apps: every built-in integration is one catalog app, shown with its connections."""
    from app.integrations import apps as builtin
    monkeypatch.setattr(catalog, "FILE", REAL_CATALOG)
    catalog.load.cache_clear()
    data = catalog.load()
    owners = {}
    for a in data["apps"]:
        for m in a["methods"]:
            if m.get("transport") == "builtin":
                owners.setdefault(m["builtin"], []).append(a["id"])
    assert set(owners) == set(builtin.CATALOG), owners
    assert all(len(v) == 1 for v in owners.values()), owners
    assert len({a["name"] for a in data["apps"]}) == len(data["apps"])
    with pytest.raises(catalog.CatalogError):
        catalog._check_app({"id": "x", "name": "X", "category": "Coding", "summary": "s", "methods": [
            {"id": "b", "label": "B", "transport": "builtin", "builtin": "fax"}]}, ["Coding"])
    monkeypatch.setattr(builtin, "FILE", tmp_path / "integrations.json")
    builtin.save([{"id": "gh1", "type": "github", "name": "My GitHub", "config": {}, "enabled": True}])
    apps = {a["id"]: a for a in c.get("/api/v1/app-catalog", headers=HEADERS).json()["apps"]}
    assert [x["name"] for x in apps["github"]["connected"]] == ["My GitHub"]
    assert apps["notion"]["connected"] == []
    r = c.post("/api/v1/app-catalog/github/install", headers=HEADERS, json={"method": "builtin"})
    assert r.status_code == 422 and "built-in form" in r.json()["detail"]
