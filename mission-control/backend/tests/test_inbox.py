"""Unified inbox: approve rest of a task, ask the agent a question, one list for all kinds."""
from fastapi.testclient import TestClient  # noqa: F401

from tests.test_agents import agents, run, submit, task  # noqa: F401
from tests.test_gateway_persistence import HEADERS, client, fake  # noqa: F401
from app.services import configurator, inbox


def pending(c):
    return c.get("/api/v1/agents/approvals", headers=HEADERS).json()["approvals"]


def test_approve_rest_of_task(agents):  # noqa: F811
    c, script, runtime, _ = agents
    script.replies["developer"] = [
        {"tool": "write_file", "args": {"path": "a.txt", "content": "1"}},
        {"tool": "write_file", "args": {"path": "b.txt", "content": "2"}},
        {"tool": "run_shell", "args": {"command": "rm -rf build"}},
        {"final": "done"},
    ]
    tid = submit(c, "developer", "write two files")
    run(runtime)
    a = pending(c)[0]
    assert c.post(f"/api/v1/agents/approvals/{a['id']}", headers=HEADERS, json={"decision": "approve_rest"}).status_code == 200
    run(runtime)
    # the second write went through on its own, the shell command still waits
    left = pending(c)
    assert len(left) == 1 and left[0]["tool"] == "run_shell"
    hist = c.get("/api/v1/agents/approvals?status=", headers=HEADERS).json()["approvals"]
    assert any(h["decided_by"] == "You (rest of this task)" and h["tool"] == "write_file" for h in hist)
    # a different task is not covered
    tid2 = submit(c, "developer", "again")
    script.replies["developer"] = [{"tool": "write_file", "args": {"path": "c.txt", "content": "3"}}, {"final": "ok"}]
    run(runtime)
    assert any(p["task_id"] == tid2 for p in pending(c))
    assert task(c, tid)["status"] == "waiting_approval"


def test_clarify_sends_question_to_agent(agents):  # noqa: F811
    c, script, runtime, _ = agents
    script.replies["developer"] = [
        {"tool": "run_shell", "args": {"command": "rm -rf build"}},
        {"final": "Explained."},
    ]
    tid = submit(c, "developer", "clean")
    run(runtime)
    a = pending(c)[0]
    assert c.post(f"/api/v1/agents/approvals/{a['id']}", headers=HEADERS, json={"decision": "clarify"}).status_code == 422
    c.post(f"/api/v1/agents/approvals/{a['id']}", headers=HEADERS,
           json={"decision": "clarify", "note": "why delete build?"})
    run(runtime)
    last = [m for aid, m in script.seen if aid == "developer"][-1][-1]["content"]
    assert "the user asks: why delete build?" in last and "Do not retry" not in last
    assert task(c, tid)["status"] == "completed"


def test_drafts_and_sends_cannot_be_approved_for_the_rest(agents):  # noqa: F811
    c, script, runtime, _ = agents
    script.replies["writer"] = [{"tool": "draft_email", "args": {"to": "a@b.c", "subject": "Hi", "body": "Hello"}},
                                {"final": "ok"}]
    submit(c, "writer", "draft a mail")
    run(runtime)
    a = pending(c)[0]
    r = c.post(f"/api/v1/agents/approvals/{a['id']}", headers=HEADERS, json={"decision": "approve_rest"})
    assert r.status_code == 422 and "one by one" in r.json()["detail"]


def test_inbox_lists_all_kinds(agents):  # noqa: F811
    c, script, runtime, _ = agents
    c.app.include_router(inbox.router)
    script.replies["developer"] = [{"tool": "run_shell", "args": {"command": "rm -rf x"}}, {"final": "ok"}]
    submit(c, "developer", "clean")
    run(runtime)
    configurator.propose([{"key": "voice.speed", "value": 1.3}], "speak faster")
    r = c.get("/api/v1/inbox", headers=HEADERS).json()
    kinds = [i["kind"] for i in r["items"]]
    assert "agent" in kinds and "settings" in kinds and r["counts"]["agent"] == 1
    agent_item = next(i for i in r["items"] if i["kind"] == "agent")
    assert agent_item["agent_name"] and agent_item["tool"] == "run_shell"
