"""Talk / chat must keep answering: background memory work never takes the local
engine away from a conversation, and a turn whose request died never blocks
the conversation ("Conversation already generating")."""
import asyncio
import json
import time

import pytest

from tests.test_gateway_persistence import HEADERS, client, fake  # noqa: F401
from app.services import ai_gateway, conversation_messages, model_operations
from app.services import user_memory as um

REAL_LEARN_LATER = um.learn_later      # before conftest swaps it for a no-op


@pytest.fixture(autouse=True)
def _reset_engine_state(monkeypatch):
    monkeypatch.setattr(ai_gateway, "lock_owner", None)
    monkeypatch.setattr(ai_gateway, "last_chat_at", 0.0)
    monkeypatch.setattr(ai_gateway, "chat_active", False)


def test_chat_waits_for_background_work_instead_of_failing(fake):  # noqa: F811
    async def scenario():
        model_operations.operation_lock = asyncio.Lock()   # this loop's lock
        await ai_gateway.reserve_chat(background=True)     # memory learning has the engine
        assert ai_gateway.lock_owner == "background"

        async def finish_background():
            await asyncio.sleep(0.2)
            ai_gateway.release_chat()
        asyncio.get_running_loop().create_task(finish_background())
        t = time.monotonic()
        await ai_gateway.reserve_chat()                     # the chat waits, then gets it
        assert ai_gateway.lock_owner == "chat" and time.monotonic() - t >= 0.15
        # background work never waits for a chat and never queues behind it
        with pytest.raises(Exception) as e:
            await ai_gateway.reserve_chat(background=True)
        assert getattr(e.value, "status_code", None) == 409
        ai_gateway.release_chat()
        assert not model_operations.operation_lock.locked()
    old = model_operations.operation_lock
    try:
        asyncio.run(scenario())
    finally:
        model_operations.operation_lock = old


def test_learning_waits_for_a_quiet_moment(monkeypatch):
    monkeypatch.setattr(ai_gateway, "chat_active", True)
    assert um._busy()
    monkeypatch.setattr(ai_gateway, "chat_active", False)
    monkeypatch.setattr(ai_gateway, "last_chat_at", time.monotonic())
    assert um._busy()
    monkeypatch.setattr(ai_gateway, "last_chat_at", time.monotonic() - um.QUIET_SECONDS - 1)
    assert not um._busy()


def test_many_back_to_back_voice_turns_with_memory_learning(client, fake, monkeypatch):  # noqa: F811
    """30 quick voice turns while memory learning keeps grabbing the local engine."""
    learned = []

    async def background_judge():
        await ai_gateway.reserve_chat(background=True)

        async def judge(messages):
            await asyncio.sleep(0.05)          # the local model thinking
            learned.append(messages[0]["content"][:12])
            return json.dumps({"facts": ["The user lives in Cedar Rapids."], "name": "Michał",
                               "summary": "Talked about the weather.", "keywords": ["weather"]})
        return judge, ai_gateway.release_chat

    monkeypatch.setattr(um, "_judge", background_judge)
    monkeypatch.setattr(um, "LEARN_DELAY", 0)
    monkeypatch.setattr(um, "QUIET_SECONDS", 0)          # learn as eagerly as possible
    monkeypatch.setattr(um, "POLL_SECONDS", 0.005)
    monkeypatch.setattr(um, "learn_later", REAL_LEARN_LATER)
    conv = client.post("/api/v1/ai/conversations", headers=HEADERS, json={"model": "auto"}).json()
    for i in range(30):
        with client.stream("POST", "/api/v1/ai/chat", headers=HEADERS, json={
                "provider": "splash", "conversation_id": conv["id"], "stream": True, "voice": True,
                "messages": [{"role": "user", "content": f"I live in Cedar Rapids, turn {i}"}]}) as r:
            assert r.status_code == 200, r.read()
            text = "".join(r.iter_text())
        assert "Hello" in text and "gateway_error" not in text, text
        time.sleep(0.03)                                 # learning starts in this gap
    time.sleep(0.3)
    msgs = client.get(f"/api/v1/ai/conversations/{conv['id']}", headers=HEADERS).json()["messages"]
    assert [m["status"] for m in msgs if m["role"] == "assistant"] == ["complete"] * 30
    assert learned, "memory learning never ran"




def test_dead_turn_does_not_block_the_conversation(client, fake, monkeypatch):  # noqa: F811
    conv = client.post("/api/v1/ai/conversations", headers=HEADERS, json={"model": "auto"}).json()
    # a turn whose request died before it could finish (browser hung up at the wrong moment)
    turn = asyncio.run(conversation_messages.begin_turn(conv["id"], "Hello?", "m", 0.6, 100))
    conversation_messages.done(turn["assistant_message_id"])
    monkeypatch.setattr(conversation_messages, "GRACE_SECONDS", 0)
    with client.stream("POST", "/api/v1/ai/chat", headers=HEADERS, json={
            "provider": "splash", "conversation_id": conv["id"], "stream": True,
            "messages": [{"role": "user", "content": "Are you still there?"}]}) as r:
        assert r.status_code == 200
        assert "Hello" in "".join(r.iter_text())
    msgs = client.get(f"/api/v1/ai/conversations/{conv['id']}", headers=HEADERS).json()["messages"]
    assert [m["status"] for m in msgs if m["role"] == "assistant"] == ["interrupted", "complete"]


def test_live_turn_still_blocks_a_second_request(client, fake):  # noqa: F811
    conv = client.post("/api/v1/ai/conversations", headers=HEADERS, json={"model": "auto"}).json()
    asyncio.run(conversation_messages.begin_turn(conv["id"], "Hello?", "m", 0.6, 100))
    r = client.post("/api/v1/ai/chat", headers=HEADERS, json={
        "provider": "splash", "conversation_id": conv["id"], "stream": True,
        "messages": [{"role": "user", "content": "again"}]})
    assert r.status_code == 409


def test_answer_that_never_starts_frees_the_engine(fake, monkeypatch):  # noqa: F811
    async def scenario():
        model_operations.operation_lock = asyncio.Lock()
        await ai_gateway.reserve_chat()
        monkeypatch.setattr(ai_gateway, "START_WITHIN", 0.05)
        ai_gateway._watch_start({"yes": False}, None, ai_gateway.release_chat)
        await asyncio.sleep(0.2)
        assert not model_operations.operation_lock.locked()
    old = model_operations.operation_lock
    try:
        asyncio.run(scenario())
    finally:
        model_operations.operation_lock = old
