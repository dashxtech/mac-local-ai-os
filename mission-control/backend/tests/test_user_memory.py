"""Layered memory about the user: explicit remember/forget, relevance, decay, learning, API."""
import asyncio
import json
import time

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from tests.test_gateway_persistence import HEADERS, client, fake  # noqa: F401
from app.services import user_memory as um


def test_remember_and_forget():
    assert um.apply_explicit("Zapamiętaj, że pracuję w DashX jako CTO") .startswith("saved")
    assert um.apply_explicit("remember that I prefer short answers").startswith("saved")
    assert um.apply_explicit("Jaka jest pogoda?") is None
    facts = [f["text"] for f in um.load()["facts"]]
    assert facts == ["pracuję w DashX jako CTO.", "I prefer short answers."]
    # the same fact again updates instead of duplicating
    um.apply_explicit("zapamiętaj że pracuję w DashX jako CTO")
    assert len(um.load()["facts"]) == 2
    assert "secret" in um.apply_explicit("remember my password is hunter2 sk-abcdefghijklmnopqrstuvwxyz123456")
    assert um.apply_explicit("zapomnij że pracuję w DashX") == "forgot 1 fact"
    assert [f["text"] for f in um.load()["facts"]] == ["I prefer short answers."]


def test_only_relevant_parts_are_used():
    data = um.load()
    data["about"] = "Marek, network engineer, writes in Polish."
    um._add_fact(data, "The user has a Mac Studio M5 Max with 128 GB.", "learned")
    um._add_fact(data, "The user runs Fortinet firewalls at work.", "learned")
    um._add_fact(data, "Answers should be short.", "you", pinned=True)
    data["episodes"].append({"id": "e1", "conversation_id": "c", "summary": "Configured a Fortinet VPN tunnel to Azure.",
                             "at": "2026-12-01T10:00:00Z", "keywords": ["fortinet", "vpn"]})
    um.save(data)
    text, info = um.context("How do I tune my Fortinet VPN?")
    assert "Fortinet firewalls" in text and "Mac Studio" not in text and "Answers should be short" in text
    assert "Azure" in text and "Marek" in text and info["facts"] == 2 and info["episodes"] == 1
    assert [f["uses"] for f in um.load()["facts"]] == [0, 1, 1]
    # cloud engines get nothing when that is off
    data = um.load()
    data["settings"]["cloud"] = False
    um.save(data)
    assert um.context("Fortinet VPN", cloud=True) == ("", None)


def test_learned_facts_fade():
    old = time.time() - 120 * 86400
    f = {"text": "x", "source": "learned", "uses": 0, "created_at": "2020-01-01T00:00:00Z", "last_used": None}
    assert um.salience(f) < 0.01
    assert um.salience({**f, "pinned": True}) == 1.0
    assert um.salience({**f, "source": "you", "created_at": um.now()}) == pytest.approx(1.0, abs=0.01)
    assert old  # noqa


def test_learning_uses_the_local_judge(monkeypatch):
    calls = []

    async def judge(msgs):
        calls.append(msgs[0]["content"][:20])
        if "Summarize" in msgs[0]["content"]:
            return json.dumps({"summary": "Planned the Telegram bot.", "keywords": ["telegram"]})
        return json.dumps({"facts": ["Użytkownik pracuje w DashX.", "password sk-abcdefghijklmnopqrstuvwxyz123456"]})
    monkeypatch.setattr(um, "JUDGE", judge)
    out = asyncio.run(um.learn("Jestem CTO w DashX i lubię krótkie odpowiedzi", "c1",
                               [{"role": "user", "content": "a"}] * 4))
    assert out == {"facts": 1, "episode": True}
    assert [f["text"] for f in um.load()["facts"]] == ["Użytkownik pracuje w DashX."]
    assert um.load()["episodes"][0]["summary"] == "Planned the Telegram bot."
    # a plain question does not wake the model
    calls.clear()
    asyncio.run(um.learn("What time is it in Tokyo?", None, None))
    assert calls == []


def test_gateway_puts_memory_in_the_system_message(client, fake):  # noqa: F811
    um.apply_explicit("remember that my firewall is a Fortinet 100F")
    conv = client.post("/api/v1/ai/conversations", headers=HEADERS, json={"model": "auto"}).json()
    with client.stream("POST", "/api/v1/ai/chat", headers=HEADERS, json={
            "provider": "splash", "conversation_id": conv["id"], "stream": True,
            "messages": [{"role": "user", "content": "Which firewall rules should I check?"}]}) as r:
        "".join(r.iter_text())
    sent = fake.requests[-1]["messages"]
    assert sent[0]["role"] == "system" and "Fortinet 100F" in sent[0]["content"]
    # memory off for one request
    with client.stream("POST", "/api/v1/ai/chat", headers=HEADERS, json={
            "provider": "splash", "stream": True, "memory": False,
            "messages": [{"role": "user", "content": "Which firewall rules should I check?"}]}) as r:
        "".join(r.iter_text())
    assert "Fortinet" not in json.dumps(fake.requests[-1]["messages"])


def test_api():
    app = FastAPI()
    app.include_router(um.router)
    with TestClient(app, base_url="http://127.0.0.1:8090", client=("127.0.0.1", 5000)) as c:
        r = c.post("/api/v1/memory/facts", headers=HEADERS, json={"text": "I live in Chicago", "pinned": True})
        assert r.status_code == 201 and r.json()["facts"][0]["pinned"]
        fid = r.json()["facts"][0]["id"]
        assert c.put("/api/v1/memory/about", headers=HEADERS, json={"about": "Marek"}).json()["about"] == "Marek"
        assert c.patch(f"/api/v1/memory/facts/{fid}", headers=HEADERS, json={"pinned": False}).json()["facts"][0]["pinned"] is False
        p = c.post("/api/v1/memory/preview", headers=HEADERS, json={"question": "weather in Chicago?"}).json()
        assert "Chicago" in p["text"] and "Marek" in p["text"]
        assert c.put("/api/v1/memory/settings", headers=HEADERS, json={"learn": False}).json()["settings"]["learn"] is False
        assert c.delete(f"/api/v1/memory/facts/{fid}", headers=HEADERS).json()["facts"] == []
        c.post("/api/v1/memory/facts", headers=HEADERS, json={"text": "x y z fact"})
        r = c.delete("/api/v1/memory", headers=HEADERS).json()
        assert r["facts"] == [] and r["about"] == "" and r["settings"]["learn"] is False


def test_name_is_saved_from_what_the_user_says():
    assert um.apply_explicit("Mi również miło poznać. Moje imię Michał, więc miło.") == "saved the user's name: Michał"
    assert um.load()["name"] == "Michał"
    # questions about the name, or the assistant's name, change nothing
    for q in ("Powiedz mi, czy pamiętasz, jak mam na imię?", "Jak masz na imię?", "call me later"):
        assert um.apply_explicit(q) is None
    text, info = um.context("Czy pamiętasz, jak mam na imię?")
    assert "The user's name: Michał." in text and info["name"]
    # a learned name never overwrites one the user gave
    assert um.set_name("Pablo", source="learned") is None and um.load()["name"] == "Michał"


def test_learning_picks_up_the_name(monkeypatch):
    async def judge(messages):
        return '{"facts": ["The user is called Anna."], "name": "Anna"}'
    monkeypatch.setattr(um, "JUDGE", judge)
    asyncio.run(um.learn("hi, I'm Anna from Kraków"))
    assert um.load()["name"] == "Anna"


def test_time_window_questions():
    from datetime import datetime
    from app.services import recall
    now = datetime(2026, 12, 18, 15, 0).astimezone()
    start, end, label = recall.window("co robiliśmy wczoraj?", now)
    assert label == "yesterday" and start.day == 17 and end.day == 18
    assert recall.window("What did we work on last week?", now)[2] == "last week"
    assert recall.window("o czym rozmawialiśmy tydzień temu", now)[2] == "about a week ago"
    assert recall.window("jakie zadania robiłem 3 dni temu", now)[0].day == 15
    # a plain question about yesterday's weather is not about our history
    assert recall.window("jaka była wczoraj pogoda w Chicago?", now) is None


def test_history_block_from_chats_and_jobs(monkeypatch):
    from app.services import recall
    monkeypatch.setattr(recall, "chats", lambda s, e, cloud=False: [] if cloud else [
        {"at": "2026-12-17T14:07:00+00:00", "kind": "chat", "title": "VMware", "question": "check VMware CVEs",
         "engine": "splash", "count": 3, "id": "c1"}])
    monkeypatch.setattr(recall, "jobs", lambda s, e, cloud=False: [
        {"at": "2026-12-17T15:00:00+00:00", "kind": "job", "title": "t", "question": "Research Fortinet advisories",
         "agent": "Supervisor", "status": "completed", "id": "t1"}])
    text, info = um.context("co robiliśmy wczoraj?")
    assert "check VMware CVEs" in text and "3 questions" in text
    assert "agent job by Supervisor (completed): Research Fortinet advisories" in text and info["history"]
    cloud_text, _ = um.context("co robiliśmy wczoraj?", cloud=True)
    assert "VMware" not in cloud_text and "Fortinet" in cloud_text
    data = um.load()
    data["settings"]["episodes"] = False
    um.save(data)
    assert um.context("co robiliśmy wczoraj?")[0] == ""


def test_chats_read_from_the_database(tmp_path, monkeypatch):
    import sqlite3
    from datetime import datetime, timedelta, timezone
    from app.services import conversation_store, recall
    db = tmp_path / "c.sqlite3"
    con = sqlite3.connect(db)
    con.executescript(conversation_store.SCHEMA)
    at = (datetime.now(timezone.utc) - timedelta(hours=1)).isoformat()
    con.execute("INSERT INTO conversations VALUES ('c1','Talk','splash','m','{}',?,?,NULL)", (at, at))
    con.execute("INSERT INTO messages (id,conversation_id,position,role,content,created_at,updated_at) "
                "VALUES ('m1','c1',0,'user','Moje imię Michał',?,?)", (at, at))
    con.execute("INSERT INTO messages (id,conversation_id,position,role,content,provider,created_at,updated_at) "
                "VALUES ('m2','c1',1,'assistant','Cześć','splash',?,?)", (at, at))
    con.commit()
    con.close()
    monkeypatch.setattr(conversation_store, "DB_PATH", db)
    found = recall.chats(datetime.now(timezone.utc) - timedelta(days=1), datetime.now(timezone.utc))
    assert [c["question"] for c in found] == ["Moje imię Michał"]
    assert recall.chats(datetime.now(timezone.utc) - timedelta(days=1), datetime.now(timezone.utc), cloud=True) == []
