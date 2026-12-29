"""The assistant introduces itself with the name from Settings; other apps' API calls do not."""
from tests.test_gateway_persistence import HEADERS, chat, client, fake, new_conversation  # noqa: F401
from app.services import assistant


def test_identity_text():
    assistant.save_settings({"enabled": True, "name": "Mac Local AI OS by DashX Technologies"})
    t = assistant.identity("codex", None)
    assert "You are Mac Local AI OS by DashX Technologies" in t and "Codex" in t and "honestly" in t
    assert "run on" not in assistant.identity("auto", None)
    assistant.save_settings({"enabled": False, "name": "x"})
    assert assistant.identity("codex") == ""


def test_chat_gets_the_name(client, fake):  # noqa: F811
    assistant.save_settings({"enabled": True, "name": "Jarvis"})
    cid = new_conversation(client)
    chat(client, cid, "jak masz na imię?")
    sent = fake.requests[-1]["messages"]
    assert sent[0]["role"] == "system" and "You are Jarvis" in sent[0]["content"]
    assert sent[-1] == {"role": "user", "content": "jak masz na imię?"}


def test_api():
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    app = FastAPI()
    app.include_router(assistant.router)
    with TestClient(app, base_url="http://127.0.0.1:8090", client=("127.0.0.1", 5000)) as c:
        r = c.put("/api/v1/assistant", headers=HEADERS, json={"enabled": True, "name": "  Mac   Helper "})
        assert r.json()["name"] == "Mac Helper" and r.json()["enabled"]
        assert c.put("/api/v1/assistant", headers=HEADERS, json={"name": ""}).json()["name"] == assistant.DEFAULT_NAME


def test_agents_introduce_themselves_with_the_company():
    assistant.save_settings({"enabled": True, "name": "Mac Local AI OS by DashX Technologies",
                             "company": "DashX Technologies", "agents": True})
    t = assistant.agent_identity("Supervisor", "claude_code", None)
    assert "Supervisor from DashX Technologies" in t and "Claude Code" in t and "honestly" in t
    p = assistant.agent_identity("Research Agent", "codex")
    assert "Research Agent from DashX Technologies" in p
    assistant.save_settings({**assistant.settings(), "agents": False})
    assert assistant.agent_identity("Supervisor") == ""
