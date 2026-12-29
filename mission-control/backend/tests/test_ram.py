"""Memory breakdown (which part of the app / which engine uses RAM) and freeing voice models."""
import asyncio
import subprocess
import sys
import time
import types

from fastapi import FastAPI
from fastapi.testclient import TestClient

from tests.test_gateway_persistence import HEADERS  # noqa: F401
from app.services import ram, voice


def test_breakdown_groups_processes(tmp_path):
    script = tmp_path / "tts_worker.py"
    script.write_text("import time\ntime.sleep(30)\n")
    proc = subprocess.Popen([sys.executable, str(script)])
    time.sleep(0.5)                      # until it has exec'd
    try:
        out = ram.breakdown()
        ids = {r["id"]: r for r in out["rows"]}
        assert ids["app"]["bytes"] > 0 and ids["voice"]["processes"] >= 1
        assert out["ours"] == sum(r["bytes"] for r in out["rows"]) and out["total"] > 0
        assert out["can_free_voice"] is True
    finally:
        proc.kill()


def test_whisper_unloads_and_frees(monkeypatch):
    holder = types.SimpleNamespace(model=object(), model_path="m")
    monkeypatch.setitem(sys.modules, "mlx_whisper.transcribe", types.SimpleNamespace(ModelHolder=holder))
    assert voice.whisper_loaded()
    out = asyncio.run(voice.free_memory())
    assert out["speech_recognition"] is True and holder.model is None and not voice.whisper_loaded()
    assert asyncio.run(voice.free_memory())["speech_recognition"] is False


def test_api():
    app = FastAPI()
    app.include_router(ram.router)
    c = TestClient(app, base_url="http://127.0.0.1:8090", client=("127.0.0.1", 5000))
    r = c.get("/api/v1/system/ram", headers=HEADERS)
    assert r.status_code == 200 and r.json()["rows"][0]["bytes"] >= 0
    r = c.post("/api/v1/system/ram/free-voice", headers=HEADERS)
    assert r.status_code == 200 and "freed" in r.json()
