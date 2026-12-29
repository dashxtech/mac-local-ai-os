"""UI polish backed by the API: handled approval notifications, expired agent
approvals, typical electricity price, this app in Services, more templates."""
import plistlib
from datetime import datetime, timedelta, timezone

from tests.test_gateway_persistence import HEADERS, client, fake  # noqa: F401
from tests.test_monitoring import hist, launchd  # noqa: F401
from tests.test_workflows import WS, create, node, run_and_wait, wf  # noqa: F401
from app.agents import store as astore
from app.monitoring import history, services
from app.workflows import notify, store
from app.workflows.templates import TEMPLATES


def test_workflow_approval_notification_is_marked_handled(wf):  # noqa: F811
    c, _ = wf
    wid = create(c, [node("ask", "approval", title="Deploy?")], [])
    run_and_wait(c, wid, until=("waiting",))
    note = c.get("/api/v1/notifications", headers=HEADERS).json()["notifications"][0]
    assert note["title"].startswith("Approval needed") and note["resolved"] is False
    assert note["link"].startswith("wf-approval:")
    ap = c.get(f"{WS}/approvals", headers=HEADERS).json()["approvals"][0]
    c.post(f"{WS}/approvals/{ap['id']}", headers=HEADERS, json={"decision": "reject"})
    d = c.get("/api/v1/notifications", headers=HEADERS).json()
    mine = next(n for n in d["notifications"] if n["id"] == note["id"])
    assert mine["resolved"] is True and mine["read"] in (1, True)


def test_old_agent_approvals_expire_and_old_read_notes_go(wf):  # noqa: F811
    c, _ = wf
    old = (datetime.now(timezone.utc) - timedelta(days=8)).isoformat()
    a = astore.create_approval("t-gone", "developer", "shell", {"command": "ls"}, "test")
    astore.update("approvals", a["id"], {"created_at": old})
    fresh = astore.create_approval("t-new", "developer", "shell", {"command": "pwd"}, "test")
    store.insert("notifications", {"id": "n-old", "level": "info", "title": "ancient", "body": "",
                                   "source": "system", "link": None, "read": 1,
                                   "created_at": (datetime.now(timezone.utc) - timedelta(days=40)).isoformat()})
    notify.notify("Developer needs approval", "shell: ls", "warning", "agent", f"approval:{a['id']}")
    d = c.get("/api/v1/notifications", headers=HEADERS).json()
    assert astore.get_approval(a["id"])["status"] == "rejected"
    assert "Expired" in astore.get_approval(a["id"])["note"]
    assert astore.get_approval(fresh["id"])["status"] == "pending"
    assert all(n["id"] != "n-old" for n in d["notifications"])
    assert d["notifications"][0]["resolved"] is True


def test_typical_electricity_price_until_set(hist):  # noqa: F811
    s = history.settings()
    assert s["electricity_price_per_kwh"] == 0.17 and s["price_is_default"] is True
    history.save_settings({"currency": "PLN"})
    assert history.settings()["electricity_price_per_kwh"] == 1.10
    assert history.stored_settings()["electricity_price_per_kwh"] == 0.0  # the typical price is never saved
    history.save_settings({"electricity_price_per_kwh": 0.9})
    s = history.settings()
    assert s["electricity_price_per_kwh"] == 0.9 and s["price_is_default"] is False


def test_this_app_has_a_name_and_health_check(launchd, tmp_path):  # noqa: F811
    folder = services.PLIST_DIRS[0][1]
    with open(folder / "com.dashx.mac-local-ai-os.plist", "wb") as f:
        plistlib.dump({"Label": "com.dashx.mac-local-ai-os", "ProgramArguments": ["/bin/true"]}, f)
    me = services.discover()["mac-local-ai-os"]
    assert me["name"] == "Mac Local AI OS (this app)"
    assert me["health_url"].endswith(":8090/api/v1/health")


def test_more_templates():
    assert len(TEMPLATES) >= 6 and len({t["id"] for t in TEMPLATES}) == len(TEMPLATES)
