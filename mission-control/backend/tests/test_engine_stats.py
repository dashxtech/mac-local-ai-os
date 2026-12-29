"""AI Engine live stats: speeds from real answers, speculative decoding, metrics groups."""
from tests.test_gateway_persistence import HEADERS, MODEL, client, fake, new_conversation  # noqa: F401
from app.system import engine_stats


def test_speculative_from_counters():
    m = {"splash_spec_draft_tokens_total": 1000.0, "splash_spec_accepted_tokens_total": 720.0,
         "splash_frontend_active": 1.0}
    s = engine_stats.speculative(m)
    assert s["acceptance"] == 0.72 and s["accepted"] == 720 and s["proposed"] == 1000
    assert engine_stats.speculative({"x_accept_rate": 81.0})["acceptance"] == 0.81
    assert engine_stats.speculative({"splash_frontend_active": 1.0}) is None
    assert engine_stats.group_of("splash_scheduler_decoding") == "Scheduler"
    assert engine_stats.group_of("splash_draft_accept_total") == "Speculative decoding"


def test_stats_endpoint_uses_real_answers(client):  # noqa: F811
    client.app.include_router(engine_stats.router)
    cid = new_conversation(client)
    r = client.post("/api/v1/ai/chat", headers=HEADERS, json={
        "provider": "splash", "model": MODEL, "conversation_id": cid,
        "messages": [{"role": "user", "content": "hi"}]})
    assert r.status_code == 200
    data = client.get("/api/v1/engine/stats", headers=HEADERS).json()
    assert data["summary"]["samples"] >= 1
    assert data["recent"][0]["provider"] == "splash"
    assert "live" in data and "metrics" in data and isinstance(data["engines"], list)
