"""Hub widgets: latest automation / workflow result."""
from fastapi import FastAPI
from fastapi.testclient import TestClient

from tests.test_gateway_persistence import HEADERS
from app.services import automations, widgets


def test_widget_shows_last_good_automation_result(tmp_path, monkeypatch):
    monkeypatch.setattr(widgets, "FILE", tmp_path / "widgets.json")
    automations.put({"id": "a1", "name": "Morning briefing", "enabled": True, "when": {"type": "manual"}, "do": []})
    automations.record({"id": "r1", "automation_id": "a1", "status": "done", "started_at": "2026-12-18T07:00:00",
                        "finished_at": "2026-12-18T07:01:00",
                        "steps": [{"type": "ask_ai", "status": "done", "output": "Sunny, 3 meetings"},
                                  {"type": "notify", "status": "done", "output": "sent"}]})
    automations.record({"id": "r2", "automation_id": "a1", "status": "failed", "started_at": "2026-12-18T08:00:00",
                        "finished_at": "2026-12-18T08:00:05", "error": "engine offline", "steps": []})
    app = FastAPI()
    app.include_router(widgets.router)
    with TestClient(app, base_url="http://127.0.0.1:8090", client=("127.0.0.1", 5000)) as c:
        r = c.get("/api/v1/widgets", headers=HEADERS).json()
        assert {"kind": "automation", "source": "a1", "name": "Morning briefing"} in r["sources"]
        assert c.post("/api/v1/widgets", headers=HEADERS, json={"kind": "automation", "source": "nope"}).status_code == 404
        r = c.post("/api/v1/widgets", headers=HEADERS, json={"kind": "automation", "source": "a1"}).json()
        w = r["widgets"][0]
        assert w["title"] == "Morning briefing" and w["text"] == "Sunny, 3 meetings"
        assert w["last_status"] == "failed" and w["error"] == "engine offline" and w["at"] == "2026-12-18T07:01:00"
        r = c.patch(f"/api/v1/widgets/{w['id']}", headers=HEADERS, json={"title": "Today", "size": "wide"}).json()
        assert r["widgets"][0]["title"] == "Today" and r["widgets"][0]["size"] == "wide"
        assert c.delete(f"/api/v1/widgets/{w['id']}", headers=HEADERS).json()["widgets"] == []


def test_text_of_outputs():
    assert widgets._text({"result": "ok"}) == "ok"
    assert widgets._text("plain") == "plain"
    assert '"a": 1' in widgets._text({"a": 1})
