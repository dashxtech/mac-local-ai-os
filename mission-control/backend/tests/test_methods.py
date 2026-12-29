"""Methods: recipes from successful agent tasks, suggested for similar tasks and scored."""
from tests.test_agents import agents, run, submit, task  # noqa: F401
from tests.test_gateway_persistence import HEADERS, client, fake  # noqa: F401
from app.agents import methods


def recipe_replies():
    return [
        {"tool": "list_files", "args": {}},
        {"tool": "write_file", "args": {"path": "report.md", "content": "# Report", "api_key": "sk-123"}},
        {"final": "Report written."},
    ]


def test_learn_suggest_and_score(agents):  # noqa: F811
    c, script, runtime, _ = agents
    from app.agents import autoapprove
    autoapprove.save({"supervisor_auto_approve": True})     # writes in its own workspace go through
    script.replies["developer"] = recipe_replies()
    t1 = submit(c, "developer", "Write a markdown report about the nginx logs")
    run(runtime)
    assert task(c, t1)["status"] == "completed"
    ms = methods.load()["methods"]
    assert len(ms) == 1 and [s["tool"] for s in ms[0]["steps"]] == ["list_files", "write_file"]
    assert "api_key" not in ms[0]["steps"][1]["args"] and ms[0]["steps"][1]["args"]["path"] == "report.md"

    # a similar task gets the method as a hint; an unrelated one does not
    script.replies["developer"] = recipe_replies()
    t2 = submit(c, "developer", "Write a short markdown report about the apache logs")
    run(runtime)
    first_user = [m for aid, m in script.seen if aid == "developer"][-3][1]["content"]
    assert "A method that worked before" in first_user and "1. list_files" in first_user
    steps = task(c, t2)["steps_log"]
    assert any(s["kind"] == "method" for s in steps)
    m = methods.load()["methods"][0]
    assert m["uses"] == 1 and m["successes"] == 2 and methods.score(m) == 0.75

    assert methods.suggest("developer", "What time is it in Tokyo?") is None
    assert methods.suggest("security", "Write a markdown report about the nginx logs") is None


def test_failures_sink_a_method():
    m = {"successes": 1, "failures": 0}
    assert methods.score(m) == 0.67
    m["failures"] = 3
    assert methods.score(m) < methods.MIN_SCORE


def test_api(agents):  # noqa: F811
    c, *_ = agents
    c.app.include_router(methods.router)
    d = methods.load()
    d["methods"].append({"id": "m1", "agent_id": "developer", "title": "Report", "example": "", "keywords": ["repor", "markd"],
                         "signature": "developer:a>b", "steps": [{"tool": "a", "args": {}}, {"tool": "b", "args": {}}],
                         "successes": 3, "failures": 1, "uses": 3, "enabled": True, "created_at": "x", "updated_at": "x",
                         "last_used": None})
    methods.save(d)
    r = c.get("/api/v1/methods", headers=HEADERS).json()
    assert r["methods"][0]["score"] == 0.67 and r["settings"] == {"enabled": True, "learn": True}
    assert c.patch("/api/v1/methods/m1", headers=HEADERS, json={"enabled": False}).json()["enabled"] is False
    assert methods.suggest("developer", "markdown report please") is None
    c.put("/api/v1/methods/settings", headers=HEADERS, json={"learn": False})
    assert methods.load()["settings"]["learn"] is False
    assert c.delete("/api/v1/methods/m1", headers=HEADERS).status_code == 204
    assert c.delete("/api/v1/methods/m1", headers=HEADERS).status_code == 404
