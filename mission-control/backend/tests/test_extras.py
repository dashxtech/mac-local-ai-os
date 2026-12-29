"""Optional components: list and one-go install queue."""
import asyncio

from tests.test_gateway_persistence import HEADERS
from app.services import extras


def test_queue_installs_in_order(monkeypatch):
    state = {"a": False, "b": False, "c": False}
    started = []

    def make(i, supported=True):
        def fn():
            return {"installed": state[i], "supported": supported, "running": False, "step": None, "error": None}
        return fn
    items = [{"id": "a", "title": "A", "about": "", "size": "1 GB", "recommended": True, "state": make("a")},
             {"id": "b", "title": "B", "about": "", "size": "", "recommended": True, "state": make("b")},
             {"id": "c", "title": "C", "about": "", "size": "", "recommended": False, "state": make("c", False)}]
    monkeypatch.setattr(extras, "ITEMS", items)
    monkeypatch.setattr(extras, "BY_ID", {i["id"]: i for i in items})

    async def start(i):
        started.append(i)
        state[i] = True
    monkeypatch.setattr(extras, "_start", start)
    state["b"] = True                               # already there: skipped
    asyncio.run(extras.run_queue(["a", "b", "c"], poll=0.01))
    assert started == ["a"]
    assert extras.QUEUE["done"] == ["a", "b"] and "c" in extras.QUEUE["failed"] and not extras.QUEUE["running"]
    listing = asyncio.run(extras.listing())
    assert [i["id"] for i in listing["items"]] == ["a", "b", "c"] and "state" not in listing["items"][0]


def test_real_items_report_state():
    out = asyncio.run(extras.listing())
    ids = {i["id"]: i for i in out["items"]}
    assert set(ids) == {"voice_input", "natural_voice", "omnivoice", "matcha", "higgs", "embedder", "helper", "sandbox", "browser"}
    assert all("installed" in i and "size" in i and "group" in i for i in ids.values())
    assert all(i.get("license") for i in ids.values() if i["id"] != "browser")
    assert "chatterbox" not in str(out).lower()          # not offered on purpose


def test_voices_need_the_engine_first():
    assert extras.with_requirements(["matcha", "higgs"]) == ["natural_voice", "matcha", "higgs"]
    assert extras.with_requirements(["natural_voice", "omnivoice"]) == ["natural_voice", "omnivoice"]


def test_higgs_needs_its_licence_and_remove_is_explicit(tmp_path, monkeypatch):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from app.services import voice
    app = FastAPI()
    app.include_router(extras.router)
    client = TestClient(app, base_url="http://127.0.0.1:8090", client=("127.0.0.1", 5000), headers=HEADERS)
    monkeypatch.setattr(voice, "SETTINGS_FILE", tmp_path / "voice.json")
    monkeypatch.setattr(voice, "_hf_cache", lambda: tmp_path / "hub")
    r = client.post("/api/v1/extras/install", json={"ids": ["higgs"]})
    assert r.status_code == 422 and "licence" in r.json()["detail"]
    r = client.post("/api/v1/extras/remove", json={"id": "browser"})
    assert r.status_code == 422
    # a downloaded Matcha in use: Remove deletes only its folder and switches Polish back to OmniVoice
    for v in voice.MATCHA_VOICES:
        d = tmp_path / "hub" / "models--machinekind--Matcha-TTS-PL-Edge-v2" / "snapshots" / "abc" / v
        d.mkdir(parents=True)
        (d / "voices.json").write_text("{}")
    other = tmp_path / "hub" / "models--mlx-community--OmniVoice-bfloat16"
    other.mkdir(parents=True)
    voice.save_settings({"multi_engine": "matcha"})
    assert voice.matcha_downloaded() and voice.repo_for("pl") == voice.MATCHA + "#female_voxcpm_2"
    assert voice.repo_for("de") == voice.OMNIVOICE          # Matcha speaks only Polish
    r = client.post("/api/v1/extras/remove", json={"id": "matcha"})
    assert r.status_code == 200
    assert not (tmp_path / "hub" / "models--machinekind--Matcha-TTS-PL-Edge-v2").exists() and other.exists()
    assert voice.settings()["multi_engine"] == "omnivoice"
