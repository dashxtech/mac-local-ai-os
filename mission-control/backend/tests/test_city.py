"""Phase 7 (168): Bot City layout and live snapshot."""
import pytest

from tests.test_agents import agents, run, submit  # noqa: F401
from tests.test_gateway_persistence import HEADERS, client, fake  # noqa: F401
from app.agents import city


@pytest.fixture
def town(agents, tmp_path, monkeypatch):  # noqa: F811
    c, script, runtime, _ = agents
    monkeypatch.setattr(city, "LAYOUT_FILE", tmp_path / "city-layout.json")
    c.app.include_router(city.router)
    return c, script, runtime


def test_snapshot_places_agents_in_rooms(town):
    c, *_ = town
    d = c.get("/api/v1/city", headers=HEADERS).json()
    rooms = {r["id"]: r for r in d["layout"]["rooms"]}
    by = {a["id"]: a for a in d["agents"]}
    assert by["developer"]["room"] == "engineering" and by["security"]["room"] == "security"
    for a in d["agents"]:
        r = rooms[a["room"]]
        assert r["x"] <= a["desk"]["x"] < r["x"] + r["w"] and r["y"] <= a["desk"]["y"] < r["y"] + r["h"]
        assert a["status"] == "idle" and a["look"]["color"].startswith("#")
    desks = [(a["desk"]["x"], a["desk"]["y"]) for a in d["agents"]]
    assert len(set(desks)) == len(desks)


def test_live_state_and_collaboration(town):
    c, script, runtime = town
    script.replies["supervisor"] = [{"tool": "delegate", "args": {"assignments": [
        {"agent": "developer", "task": "write x"}]}}]
    script.replies["developer"] = [{"tool": "write_file", "args": {"path": "x", "content": "1"}}]
    submit(c, "supervisor", "goal")
    run(runtime)
    d = c.get("/api/v1/city", headers=HEADERS).json()
    by = {a["id"]: a for a in d["agents"]}
    assert by["developer"]["status"] == "waiting_approval" and by["developer"]["approvals"] == 1
    assert by["supervisor"]["status"] == "waiting" and by["supervisor"]["task"]["title"]
    assert any(set(g["agents"]) == {"supervisor", "developer"} for g in d["collaborations"])
    assert d["pending_approvals"] == 1 and d["counts"]["waiting_approval"] == 1
    assert any(s["agent_id"] == "developer" and s["text"] == "needs approval for write_file"
               for s in d["activity"])


def test_layout_edit_validation_and_reset(town):
    c, *_ = town
    layout = c.get("/api/v1/city/layout", headers=HEADERS).json()
    layout["rooms"][0]["name"] = "HQ"
    layout["assignments"]["developer"] = "research"
    layout["appearance"]["developer"] = {"color": "#123456", "accessory": "cap"}
    r = c.put("/api/v1/city/layout", headers=HEADERS, json=layout)
    assert r.status_code == 200, r.text
    d = c.get("/api/v1/city", headers=HEADERS).json()
    dev = next(a for a in d["agents"] if a["id"] == "developer")
    assert dev["room"] == "research" and dev["look"] == {"color": "#123456", "accessory": "cap"}
    bad = dict(layout, rooms=layout["rooms"] + [dict(layout["rooms"][0], id="dup2")])
    assert c.put("/api/v1/city/layout", headers=HEADERS, json=bad).status_code == 422
    bad = dict(layout, assignments={"developer": "nowhere"})
    assert c.put("/api/v1/city/layout", headers=HEADERS, json=bad).status_code == 422
    room = dict(layout["rooms"][0], x=27)
    bad = dict(layout, rooms=[room] + layout["rooms"][1:])
    assert c.put("/api/v1/city/layout", headers=HEADERS, json=bad).status_code == 422
    assert c.delete("/api/v1/city/layout", headers=HEADERS).json()["rooms"][0]["name"] == "Command"


def test_old_default_layout_is_upgraded_to_main_hall():
    from app.agents import city
    old = {"rooms": [{"id": k, "name": k, "kind": "office", "x": x, "y": y, "w": w, "h": h, "color": "#111111"}
                     for k, (x, y, w, h) in city.OLD_DEFAULT_POS.items()], "assignments": {}, "appearance": {}}
    new = city._upgrade_old_default(old)
    pos = {r["id"]: (r["x"], r["y"]) for r in new["rooms"]}
    assert pos["command"] == (0, 0) and pos["security"] == (0, 10) and pos["lounge"] == (32, 0)
    city.validate(city.Layout(**new).model_dump())


def test_new_agents_move_into_the_fitting_office(town):
    c, *_ = town
    body = {"name": "Hacker", "role": "Pentest · Red team", "description": "Finds weak spots in my own systems",
            "instructions": "Only in scope.", "tools": ["site_check", "http_get"]}
    r = c.post("/api/v1/agents", headers=HEADERS, json=body)
    assert r.status_code == 201, r.text
    hid = r.json()["id"]
    for i in range(6):  # more agents than the security office has desks
        c.post("/api/v1/agents", headers=HEADERS, json={**body, "name": f"Hacker {i}"})
    d = c.get("/api/v1/city", headers=HEADERS).json()
    by = {a["id"]: a for a in d["agents"]}
    assert by[hid]["room"] == "security"
    per = {}
    for a in d["agents"]:
        per[a["room"]] = per.get(a["room"], 0) + 1
    assert max(n for room, n in per.items()) <= city.DESKS_PER_OFFICE
    desks = [(a["room"], a["desk"]["x"], a["desk"]["y"]) for a in d["agents"]]
    assert len(set(desks)) == len(desks)
    # the Supervisor sees the new agent and can delegate to it
    from app.agents import runtime as rt, store
    prompt = rt.system_prompt(store.get_agent("supervisor"), {"id": "t", "title": "x", "input": "x"})
    assert f"- {hid}: Hacker" in prompt
