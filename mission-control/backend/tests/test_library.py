"""Ready-made library: agents and skills from marketplace/library, added with one click."""
import json

from tests.test_gateway_persistence import HEADERS, client, fake  # noqa: F401 - fixtures
from tests.test_usage import usage  # noqa: F401 - fixture
from app.agents import store as astore, tools as atools
from app.usage import marketplace as mk

ICONS_FILE = mk.LIBRARY_DIR.parent.parent / "frontend" / "src" / "lib" / "libraryIcons.ts"


def entries(kind):
    return [e for k, e in mk.library_entries() if k == kind]


def test_library_is_big_complete_and_valid():
    agents, skills = entries("agent"), entries("skill")
    assert len(agents) >= 30 and len(skills) >= 50
    tools = set(atools.TOOLS)
    builtin_ids = {a["id"] for a in __import__("app.agents.defaults", fromlist=["x"]).DEFAULT_AGENTS}
    icons = ICONS_FILE.read_text()
    seen = set()
    for kind, e in mk.library_entries():
        pid = f"{kind}-{e['id']}"
        assert pid not in seen, pid
        seen.add(pid)
        for field in ("id", "name", "category", "icon", "description", "instructions", "examples"):
            assert e.get(field), f"{pid} has no {field}"
        assert len(e["description"]) <= 160, pid
        assert set(e.get("tools") or []) <= tools, pid
        assert f"'{e['icon']}'" in icons, f"{pid}: icon {e['icon']} missing in libraryIcons.ts"
        if kind == "agent":
            assert e["model"] in mk.MODELS and e.get("role"), pid
        else:
            assert e.get("agents") and set(e["agents"]) <= builtin_ids, pid
        pkg, rep = mk.verify(mk.library_package(kind, e), builtin=True)
        assert rep["trust"] == "builtin"
    # no clash with the hand-made packages
    shipped = {json.loads(f.read_text())["package"]["id"] for f in mk.BUILTIN_DIR.glob("*.laios.json")}
    assert not shipped & seen


def test_catalog_shows_library_with_details(usage):  # noqa: F811
    c, _ = usage
    pk = c.get("/api/v1/marketplace", headers=HEADERS).json()["packages"]
    item = next(p for p in pk if p["id"] == "agent-code-reviewer")
    assert item["library"] and item["icon"] == "code" and item["model"] == "strong"
    assert item["examples"] and item["trust"] == "builtin" and not item.get("error")
    sk = next(p for p in pk if p["id"] == "skill-conventional-commits")
    assert sk["suggested_agents"] == ["developer"]
    assert not [p for p in pk if p.get("error")]


def test_one_click_add_agent_and_skill(usage, monkeypatch):  # noqa: F811
    c, _ = usage
    from app.agents import llm, runtime
    runtime.seed_defaults()
    monkeypatch.setattr(llm, "local_default", lambda: "ollama-local")
    r = c.post("/api/v1/marketplace/agent-test-writer/install", headers=HEADERS, json={})
    assert r.status_code == 200, r.text
    aid = r.json()["created"]["agents"]["test-writer"]
    ag = astore.get_agent(aid)
    assert ag["name"] == "Test Writer" and "run_shell" in ag["tools"] and ag["provider"] == "ollama-local"
    assert ag["instructions"].startswith("You write tests.")
    item = next(p for p in mk.catalog() if p["id"] == "agent-test-writer")
    assert item["installed"] == "1.0.0" and item["created"]["agents"]["test-writer"] == aid
    # skill without a choice goes into the agents it is made for
    r = c.post("/api/v1/marketplace/skill-test-first/install", headers=HEADERS, json={})
    assert r.status_code == 200, r.text
    assert r.json()["created"]["skills"]["test-first"] == ["developer"]
    assert "<!-- skill:test-first -->" in astore.get_agent("developer")["instructions"]
    # changing the choice later takes the skill out of agents that were unticked
    mk.install("skill-test-first", ["reviewer"])
    assert "skill:test-first" not in astore.get_agent("developer")["instructions"]
    assert "<!-- skill:test-first -->" in astore.get_agent("reviewer")["instructions"]
    # an explicit empty choice is still respected
    r = c.post("/api/v1/marketplace/skill-tldr/install", headers=HEADERS, json={"skill_agents": []})
    assert r.json()["created"]["skills"]["tldr"] == []
    # remove both
    assert c.post("/api/v1/marketplace/skill-test-first/uninstall", headers=HEADERS).status_code == 200
    assert "skill:test-first" not in astore.get_agent("reviewer")["instructions"]
    assert c.post("/api/v1/marketplace/agent-test-writer/uninstall", headers=HEADERS).status_code == 200
    assert astore.get_agent(aid) is None


def test_mac_helper_has_only_mac_control_and_always_asks(usage, monkeypatch):  # noqa: F811
    c, _ = usage
    from app.agents import autoapprove, llm, runtime
    runtime.seed_defaults()
    monkeypatch.setattr(llm, "local_default", lambda: "ollama-local")
    assert not any("mac_control" in (a["tools"] or []) for a in astore.list_agents())
    item = next(p for p in mk.catalog() if p["id"] == "agent-mac-helper")
    assert "Settings > Mac control" in item["description"] and mk.RISKY_TOOLS["mac_control"] in item["permissions"]
    r = c.post("/api/v1/marketplace/agent-mac-helper/install", headers=HEADERS, json={})
    assert r.status_code == 200, r.text
    ag = astore.get_agent(r.json()["created"]["agents"]["mac-helper"])
    assert ag["tools"] == ["mac_control"] and ag["provider"] == "ollama-local" and not ag["network"]
    assert ag["approval_mode"] == "dangerous"
    for action in ("open", "click", "type", "press"):
        assert atools.needs_approval(ag, "mac_control", {"action": action})
    assert "mac_control" in autoapprove.ALWAYS_YOU          # never approved by the Supervisor
    # nobody else got the tool
    assert [a["id"] for a in astore.list_agents() if "mac_control" in (a["tools"] or [])] == [ag["id"]]


def test_broken_library_entry_does_not_hide_others(usage, tmp_path, monkeypatch):  # noqa: F811
    lib = tmp_path / "library"
    lib.mkdir()
    (lib / "agents.json").write_text(json.dumps({"items": [
        {"id": "ok-one", "name": "OK", "description": "d", "instructions": "i", "tools": ["read_file"]},
        {"id": "bad-one", "name": "Bad", "description": "d", "instructions": "i", "tools": ["format_disk"]}]}))
    monkeypatch.setattr(mk, "LIBRARY_DIR", lib)
    pk = {p["id"]: p for p in mk.catalog()}
    assert not pk["agent-ok-one"].get("error")
    assert "unknown tools" in pk["library:agent-bad-one"]["error"]
