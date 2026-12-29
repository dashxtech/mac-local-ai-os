import json
import sqlite3

from tests.test_gateway_persistence import HEADERS, client, fake  # noqa: F401
from app.services import presets


def make_webui_db(path):
    con = sqlite3.connect(path)
    con.execute("CREATE TABLE model (id TEXT, user_id TEXT, base_model_id TEXT,"
                " name TEXT, params TEXT, meta TEXT, updated_at INT,"
                " created_at INT, is_active INT, version_id TEXT)")
    con.execute("INSERT INTO model VALUES (?,?,?,?,?,?,?,?,?,?)", (
        "qwen4--fast", "u", "bc/Qwen4-8bit", "Qwen4 — Fast",
        json.dumps({"system": "Be fast.", "temperature": 0,
                    "max_tokens": 8192, "reasoning_effort": "none"}),
        json.dumps({"description": "Fast"}), 0, 0, 1, None))
    con.execute("INSERT INTO model VALUES (?,?,?,?,?,?,?,?,?,?)", (
        "qwen4--deep", "u", "bc/Qwen4-8bit", "Qwen4 — Deep",
        json.dumps({"system": "Think.", "temperature": 0.6,
                    "max_tokens": 32768, "reasoning_effort": "high"}),
        "{}", 0, 0, 1, None))
    con.commit()
    con.close()


def setup(client, tmp_path, monkeypatch):  # noqa: F811
    client.app.include_router(presets.router)
    monkeypatch.setattr(presets, "PRESETS_FILE", tmp_path / "presets.json")
    db = tmp_path / "webui.db"
    make_webui_db(db)
    monkeypatch.setattr(presets, "OPEN_WEBUI_DBS", [db])


def test_import_from_open_webui(client, tmp_path, monkeypatch):  # noqa: F811
    setup(client, tmp_path, monkeypatch)
    r = client.post("/api/v1/ai/presets/import-openwebui", headers=HEADERS)
    assert r.status_code == 200, r.text
    assert sorted(r.json()["imported"]) == ["qwen4-deep", "qwen4-fast"]

    items = {p["id"]: p for p in client.get(
        "/api/v1/ai/presets", headers=HEADERS).json()["presets"]}
    fast, deep = items["qwen4-fast"], items["qwen4-deep"]
    assert fast["temperature"] == 0 and fast["reasoning"] == "none"
    assert fast["system_prompt"] == "Be fast." and fast["max_tokens"] == 8192
    assert deep["temperature"] == 0.6 and deep["reasoning"] == "high"
    assert deep["max_tokens"] == 32768


def test_crud(client, tmp_path, monkeypatch):  # noqa: F811
    setup(client, tmp_path, monkeypatch)
    body = {"name": "Mine", "temperature": 0.2, "reasoning": "low"}
    r = client.post("/api/v1/ai/presets", headers=HEADERS, json=body)
    assert r.status_code == 201
    assert client.post("/api/v1/ai/presets", headers=HEADERS,
                       json=body).status_code == 409
    body["temperature"] = 0.3
    assert client.put("/api/v1/ai/presets/mine", headers=HEADERS,
                      json=body).json()["temperature"] == 0.3
    assert client.delete("/api/v1/ai/presets/mine",
                         headers=HEADERS).status_code == 204


def test_preset_used_in_chat_and_benchmark(client, fake, tmp_path, monkeypatch):  # noqa: F811
    setup(client, tmp_path, monkeypatch)
    client.post("/api/v1/ai/presets/import-openwebui", headers=HEADERS)

    from app.services import benchmarks
    client.app.include_router(benchmarks.router)
    monkeypatch.setattr(benchmarks, "RESULTS", tmp_path / "bench.jsonl")
    monkeypatch.setattr(benchmarks, "inventory", lambda: {"configured_profile": "v1"})
    monkeypatch.setattr(presets, "PRESETS_FILE", tmp_path / "presets.json")

    lines = []
    for delta in ({"reasoning_content": "thinking hard"}, {"content": "<think>x</think>"},
                  {"content": "Answer"}):
        lines += ["data: " + json.dumps({"choices": [{"delta": delta}]}), ""]
    lines += ["data: [DONE]", ""]
    fake.reply = ("\n".join(lines) + "\n").encode()

    r = client.post("/api/v1/models/benchmarks", headers=HEADERS,
                    json={"suite": "quick", "preset": "qwen4-deep"})
    case = r.json()["cases"][0]
    assert case["reasoning_effort"] == "high"
    assert case["reasoning_chars"] > 0
    assert case["time_to_answer_s"] is not None
    assert r.status_code == 201, r.text
    sent = fake.requests[-1]
    assert sent["reasoning_effort"] == "high"
    assert sent["temperature"] == 0.6
    assert sent["messages"][0] == {"role": "system", "content": "Think."}
    cmp = client.get("/api/v1/models/benchmarks", headers=HEADERS).json()["comparison"]
    assert cmp[0]["preset"] == "Qwen4 — Deep"
