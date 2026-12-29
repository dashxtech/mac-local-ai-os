"""172B: app integrations - connect/validate, test, app_read via agents,
app_send always waits for the user's OK and can be edited."""
import json

import httpx
import pytest

from tests.test_agents import agents, run, submit, task  # noqa: F401
from tests.test_gateway_persistence import HEADERS, client, fake  # noqa: F401
from app.agents import tools
from app.integrations import api as apps_api
from app.integrations import apps
from app.services import vault


class Upstream:
    def __init__(self):
        self.calls = []

    def handler(self, request):
        body = request.content.decode() if request.content else ""
        self.calls.append((request.method, str(request.url), dict(request.headers), body))
        host = request.url.host
        if host.endswith("myshopify.com"):
            if request.headers.get("x-shopify-access-token") != "shpat_good":
                return httpx.Response(401, json={"errors": "bad"})
            if request.url.path.endswith("/customers/count.json"):
                return httpx.Response(200, json={"count": 42})
            return httpx.Response(200, json={"orders": [
                {"name": "#1001", "created_at": "2026-12-01T10:00:00Z", "total_price": "99.00",
                 "currency": "EUR", "financial_status": "paid", "fulfillment_status": None}]})
        if host == "api.github.com":
            if request.url.path == "/user":
                return httpx.Response(200, json={"login": "octo"})
            return httpx.Response(200, json=[
                {"number": 7, "title": "Bug", "user": {"login": "a"}, "html_url": "https://x/7"},
                {"number": 8, "title": "PR", "user": {"login": "b"}, "html_url": "https://x/8",
                 "pull_request": {}}])
        if host == "hooks.slack.com" or host == "hooks.zapier.com":
            return httpx.Response(200, text="ok")
        return httpx.Response(404)


@pytest.fixture
def up(tmp_path, monkeypatch):
    monkeypatch.setenv("LOCAL_AI_VAULT_DIR", str(tmp_path / "vault"))
    monkeypatch.setattr(vault, "META_FILE", tmp_path / "vault.json")
    monkeypatch.setattr(apps, "FILE", tmp_path / "integrations.json")
    u = Upstream()
    monkeypatch.setattr(apps, "transport", httpx.MockTransport(u.handler))
    return u


@pytest.fixture
def c(client, up):  # noqa: F811
    client.app.include_router(apps_api.router)
    return client


def connect(c, **body):
    return c.post("/api/v1/integrations", headers=HEADERS, json=body)


def test_catalog_connect_and_validation(c, up):
    r = c.get("/api/v1/integrations", headers=HEADERS)
    assert {x["type"] for x in r.json()["catalog"]} >= {"webhook", "slack", "shopify", "github",
                                                         "notion", "imap"}
    assert connect(c, type="shopify", name="Store", config={"shop": "evil.com"},
                   secret="shpat_good").status_code == 422
    assert connect(c, type="slack", name="S", secret="https://evil.com/x").status_code == 422
    assert connect(c, type="webhook", name="Z", secret="http://hooks.zapier.com/x").status_code == 422
    assert connect(c, type="shopify", name="Store", config={"shop": "my-shop.myshopify.com"}
                   ).status_code == 422  # token missing
    r = connect(c, type="shopify", name="My Store", config={"shop": "my-shop.myshopify.com"},
                secret="shpat_good")
    assert r.status_code == 201 and r.json()["has_secret"]
    # the token is never stored in integrations.json or returned
    assert "shpat_good" not in apps.FILE.read_text()
    assert "shpat_good" not in json.dumps(c.get("/api/v1/integrations", headers=HEADERS).json())
    t = c.post("/api/v1/integrations/my-store/test", headers=HEADERS).json()
    assert t == {"ok": True, "message": "Customers: 42"}
    c.put("/api/v1/integrations/my-store", headers=HEADERS, json={"secret": "shpat_bad"})
    t = c.post("/api/v1/integrations/my-store/test", headers=HEADERS).json()
    assert not t["ok"] and "401" in t["message"]
    assert apps.get("my-store")["last_ok"] is False
    assert c.delete("/api/v1/integrations/my-store", headers=HEADERS).status_code == 200
    assert vault.get_secret("app-my-store") is None
    assert "app-my-store" not in vault.load_meta()


def test_webhook_test_does_not_call_it(c, up):
    connect(c, type="webhook", name="Zap", secret="https://hooks.zapier.com/hooks/catch/1/a")
    assert c.post("/api/v1/integrations/zap/test", headers=HEADERS).json()["ok"]
    assert up.calls == []


def test_routes_need_sign_in(c, up):
    assert c.get("/api/v1/integrations").status_code == 401
    assert c.post("/api/v1/integrations", json={}).status_code == 401


def test_agent_reads_app(agents, up, monkeypatch):  # noqa: F811
    cl, script, runtime, _ = agents
    cl.app.include_router(apps_api.router)
    connect(cl, type="github", name="GitHub", config={"default_repo": "me/app"}, secret="ghp_x")
    research = next(a for a in cl.get("/api/v1/agents", headers=HEADERS).json()["agents"]
                    if a["id"] == "research")
    assert "app_read" in research["tools"] and "app_send" not in research["tools"]
    script.replies["research"] = [
        {"tool": "app_read", "args": {"app": "github", "action": "issues"}},
        {"final": "One open issue."},
    ]
    tid = submit(cl, "research", "What is open?")
    run(runtime)
    t = task(cl, tid)
    assert t["status"] == "completed", t
    obs = json.dumps(t)
    assert "#7 Bug" in obs and "#8 PR" not in obs  # issues list skips pull requests
    assert up.calls[0][2]["authorization"] == "Bearer ghp_x"
    assert apps.get("github")["reads"] == 1
    # an unknown action is refused before any call
    with pytest.raises(tools.ToolError):
        tools.check_args("app_read", {"app": "github", "action": "delete_repo"})


def test_app_send_waits_and_can_be_edited(agents, up):  # noqa: F811
    cl, script, runtime, _ = agents
    cl.app.include_router(apps_api.router)
    connect(cl, type="slack", name="Team", secret="https://hooks.slack.com/services/T/B/x")
    for mode in ("all", "dangerous", "none"):
        assert tools.needs_approval({"approval_mode": mode}, "app_send", {"text": "x"})
    script.replies["writer"] = [
        {"tool": "app_send", "args": {"app": "Team", "text": "Release is out"}},
        {"final": "Posted."},
    ]
    tid = submit(cl, "writer", "Tell the team")
    run(runtime)
    assert task(cl, tid)["status"] == "waiting_approval"
    assert up.calls == []
    a = cl.get("/api/v1/agents/approvals", headers=HEADERS).json()["approvals"][0]
    ok = cl.post(f"/api/v1/agents/approvals/{a['id']}", headers=HEADERS,
                 json={"decision": "approve", "args": {"app": "Team", "text": "Release 1.0 is out"}})
    assert ok.status_code == 200, ok.text
    run(runtime)
    assert task(cl, tid)["status"] == "completed"
    method, url, _, body = up.calls[0]
    assert url.startswith("https://hooks.slack.com/") and json.loads(body) == {"text": "Release 1.0 is out"}
    assert apps.get("team")["sends"] == 1


def test_read_only_apps_refuse_send(up):
    apps.add("github", "GH", {})
    with pytest.raises(tools.ToolError):
        tools.check_args("app_send", {"app": "GH", "text": "hi"})
    with pytest.raises(tools.ToolError):
        tools.check_args("app_read", {"app": "nothing", "action": "issues"})
