"""Voice input: WAV from the browser -> Whisper on the Mac."""
import io
import math
import wave

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from tests.test_gateway_persistence import HEADERS
from app.services import voice


def wav(seconds=1.0, rate=16000):
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        n = int(seconds * rate)
        w.writeframes(b"".join(int(8000 * math.sin(i / 10)).to_bytes(2, "little", signed=True) for i in range(n)))
    return buf.getvalue()


@pytest.fixture
def vc(tmp_path, monkeypatch):
    monkeypatch.setattr(voice, "SETTINGS_FILE", tmp_path / "voice.json")
    seen = {}

    def engine(audio, model, language):
        seen.update(n=len(audio), model=model, language=language)
        return {"text": " Jaka jest pogoda jutro? ", "language": "pl"}
    monkeypatch.setattr(voice, "ENGINE", engine)
    app = FastAPI()
    app.include_router(voice.router)
    with TestClient(app, base_url="http://127.0.0.1:8090", client=("127.0.0.1", 5000)) as c:
        c.seen = seen
        yield c


def test_transcribe(vc):
    r = vc.post("/api/v1/ai/voice/transcribe", headers=HEADERS, content=wav(1.0))
    assert r.status_code == 200, r.text
    assert r.json()["text"] == "Jaka jest pogoda jutro?" and r.json()["seconds"] == 1.0
    assert vc.seen["n"] == 16000 and vc.seen["model"] == voice.DEFAULT_MODEL
    # too short = nothing, not an error
    assert vc.post("/api/v1/ai/voice/transcribe", headers=HEADERS, content=wav(0.1)).json()["text"] == ""
    assert vc.post("/api/v1/ai/voice/transcribe", headers=HEADERS, content=b"nope").status_code == 422


def test_settings_and_status(vc):
    st = vc.get("/api/v1/ai/voice", headers=HEADERS).json()
    assert st["ready"] and st["installed"]
    r = vc.put("/api/v1/ai/voice", headers=HEADERS, json={"model": "mlx-community/whisper-small-mlx", "language": "pl"})
    assert r.status_code == 200 and r.json()["model"].endswith("small-mlx")
    vc.post("/api/v1/ai/voice/transcribe", headers=HEADERS, content=wav(0.5))
    assert vc.seen["language"] == "pl"
    assert vc.put("/api/v1/ai/voice", headers=HEADERS, json={"model": "evil/model"}).status_code == 422


def test_hallucination_in_silence_is_dropped(vc, monkeypatch):
    monkeypatch.setattr(voice, "ENGINE", lambda a, m, l: {"text": "Dziękuję.", "language": "pl"})
    assert vc.post("/api/v1/ai/voice/transcribe", headers=HEADERS, content=wav(1)).json()["text"] == ""


@pytest.fixture
def speech(vc, monkeypatch):
    said = []

    def tts(text, lang, voice, speed):
        said.append((text, lang, voice, speed))
        return wav(0.2, 24000)
    monkeypatch.setattr(voice, "TTS_ENGINE", tts)
    vc.said = said
    return vc


def test_speak_natural_voice(speech):
    r = speech.post("/api/v1/ai/voice/speak", headers=HEADERS, json={"text": "Hello   there.", "lang": "en-US"})
    assert r.status_code == 200 and r.headers["content-type"] == "audio/wav"
    assert r.content[:4] == b"RIFF" and "x-voice-ms" in r.headers
    assert speech.said[-1] == ("Hello there.", "en", voice.DEFAULT_EN_VOICE, 1.0)
    speech.post("/api/v1/ai/voice/speak", headers=HEADERS, json={"text": "Cześć!", "lang": "pl-PL", "voice": "am_adam"})
    assert speech.said[-1][1:3] == ("pl", None)
    # no natural voice for this language: the browser uses the system voice
    assert speech.post("/api/v1/ai/voice/speak", headers=HEADERS, json={"text": "Hola", "lang": "xx"}).status_code == 404


def test_speech_settings(speech):
    st = speech.get("/api/v1/ai/voice", headers=HEADERS).json()["speech"]
    assert st["active"] and st["mode"] == "natural" and st["languages"]["pl"]["chosen"]
    r = speech.put("/api/v1/ai/voice/speech", headers=HEADERS,
                   json={"mode": "natural", "en_voice": "bm_george", "speed": 1.1, "languages": ["pl", "de"]})
    assert r.status_code == 200, r.text
    sp = r.json()["speech"]
    assert sp["en_voice"] == "bm_george" and sp["speed"] == 1.1 and sp["languages"]["de"]["chosen"]
    # whisper settings stay
    assert speech.get("/api/v1/ai/voice", headers=HEADERS).json()["model"] == voice.DEFAULT_MODEL
    speech.post("/api/v1/ai/voice/speak", headers=HEADERS, json={"text": "Hi", "lang": "en"})
    assert speech.said[-1][2:] == ("bm_george", 1.1)
    assert speech.put("/api/v1/ai/voice/speech", headers=HEADERS, json={"en_voice": "evil"}).status_code == 422
    assert speech.put("/api/v1/ai/voice/speech", headers=HEADERS, json={"languages": ["xx"]}).status_code == 422
    assert speech.post("/api/v1/ai/voice/warm", headers=HEADERS, json={"languages": ["pl"]}).json()["warming"]


def test_worker_wav():
    pytest.importorskip("numpy")
    from app.services import tts_worker
    data, seconds = tts_worker.to_wav([0.0, 0.5, -2.0, 0.25] * 600, 24000)
    with wave.open(io.BytesIO(data)) as w:
        assert w.getframerate() == 24000 and w.getnframes() == 2400
    assert seconds == 0.1


def test_voice_downloaded_needs_config(tmp_path, monkeypatch, vc):
    monkeypatch.setenv("HF_HUB_CACHE", str(tmp_path))
    snap = tmp_path / "models--mlx-community--OmniVoice-bfloat16" / "snapshots" / "abc"
    snap.mkdir(parents=True)
    (snap / "README.md").write_text("x")
    assert not voice.model_downloaded(voice.OMNIVOICE)      # refused / half download
    assert not voice.voice_downloaded("pl")
    (snap / "config.json").write_text("{}")
    assert voice.voice_downloaded("pl") and voice.repo_for("pl") == voice.OMNIVOICE
    assert voice.repo_for("en") == voice.KOKORO
    voice.save_settings({"en_engine": "omnivoice"})
    assert voice.repo_for("en") == voice.OMNIVOICE and voice.voice_downloaded("en")


def test_omnivoice_failure_falls_back(monkeypatch, tmp_path):
    """A broken reference clip: retry without it; English then falls back to Kokoro, not the system voice."""
    import asyncio
    import base64
    import wave
    from app.services import voice as v
    monkeypatch.setattr(v, "DATA_DIR", tmp_path)
    monkeypatch.setattr(v, "_BAD_REF", {})
    (tmp_path / "tts-voices").mkdir()
    empty = tmp_path / "tts-voices" / "ref-en.wav"
    with wave.open(str(empty), "wb") as w:
        w.setnchannels(1); w.setsampwidth(2); w.setframerate(24000); w.writeframes(b"")
    assert not v._ref_ok(empty)
    monkeypatch.setattr(v, "tts_installed", lambda: True)
    monkeypatch.setattr(v, "voice_downloaded", lambda code, s=None: True)
    monkeypatch.setattr(v, "model_downloaded", lambda repo, need="config.json": True)
    monkeypatch.setattr(v, "REF_DIR", tmp_path / "tts-voices")
    monkeypatch.setattr(v, "ref_for", lambda code: (str(empty), None))
    real = v.settings()
    monkeypatch.setattr(v, "settings", lambda: {**real, "en_engine": "omnivoice"})
    calls = []

    class FakeWorker:
        async def request(self, req):
            calls.append((req["repo"], req.get("ref")))
            if req["repo"] == v.OMNIVOICE:
                raise RuntimeError("ValueError: [conv] Spatial dimensions of input after padding cannot be smaller")
            return {"wav": base64.b64encode(b"RIFFkokoro").decode(), "ms": 5}
    monkeypatch.setattr(v, "WORKER", FakeWorker())
    wav, _ = asyncio.run(v.speak("Hi.", "en"))
    assert wav == b"RIFFkokoro"
    assert calls == [(v.OMNIVOICE, str(empty)), (v.OMNIVOICE, None), (v.KOKORO, None)]
    assert not empty.exists() and "en" in v._BAD_REF


def test_higgs_is_optional_and_needs_its_licence(vc, tmp_path, monkeypatch):
    """Higgs TTS 3: never chosen without the accepted licence and a download; then other
    languages use it, and it falls back to OmniVoice when it fails."""
    monkeypatch.setenv("HF_HUB_CACHE", str(tmp_path))
    st = vc.get("/api/v1/ai/voice", headers=HEADERS).json()["speech"]
    assert st["multi_engine"] == "omnivoice" and not st["higgs"]["licensed"] and "Non-Commercial" in st["higgs"]["license"]
    # choosing it before download + licence is refused
    r = vc.put("/api/v1/ai/voice/speech", headers=HEADERS, json={"multi_engine": "higgs"})
    assert r.status_code == 409
    assert vc.post("/api/v1/ai/voice/speech/higgs", headers=HEADERS, json={"accept_license": False}).status_code == 422
    # a hand-edited settings file without the licence still means OmniVoice
    voice.save_settings({"multi_engine": "higgs"})
    assert voice.repo_for("pl") == voice.OMNIVOICE
    voice.save_settings({"higgs_license": "2026-12-19T00:00:00+0000"})
    assert voice.repo_for("pl") == voice.HIGGS and voice.repo_for("en") == voice.KOKORO
    assert voice.natural_status()["languages"]["pl"]["label"] == "Polish (Higgs)"
    snap = tmp_path / "models--bosonai--higgs-tts-3-4b" / "snapshots" / "a"
    snap.mkdir(parents=True)
    (snap / "config.json").write_text("{}")
    r = vc.put("/api/v1/ai/voice/speech", headers=HEADERS, json={"multi_engine": "higgs", "en_engine": "higgs"})
    assert r.status_code == 200 and r.json()["speech"]["multi_engine"] == "higgs"


def test_higgs_failure_falls_back_to_omnivoice(monkeypatch):
    import asyncio
    import base64
    from app.services import voice as v
    monkeypatch.setattr(v, "tts_installed", lambda: True)
    monkeypatch.setattr(v, "voice_downloaded", lambda code, s=None: True)
    monkeypatch.setattr(v, "model_downloaded", lambda repo, need="config.json": True)
    monkeypatch.setattr(v, "ref_for", lambda code: (None, None))
    real = v.settings()
    monkeypatch.setattr(v, "settings", lambda: {**real, "multi_engine": "higgs", "higgs_license": "x"})
    calls = []

    class FakeWorker:
        async def request(self, req):
            calls.append(req["repo"])
            if req["repo"] == v.HIGGS:
                raise RuntimeError("out of memory")
            return {"wav": base64.b64encode(b"RIFFomni").decode(), "ms": 5}
    monkeypatch.setattr(v, "WORKER", FakeWorker())
    wav, _ = asyncio.run(v.speak("Cześć.", "pl"))
    assert wav == b"RIFFomni" and calls == [v.HIGGS, v.OMNIVOICE]


def test_matcha_speaks_polish_only_and_falls_back(monkeypatch):
    import asyncio
    import base64
    from app.services import voice as v
    monkeypatch.setattr(v, "tts_installed", lambda: True)
    monkeypatch.setattr(v, "voice_downloaded", lambda code, s=None: True)
    monkeypatch.setattr(v, "model_downloaded", lambda repo, need="config.json": True)
    monkeypatch.setattr(v, "ref_for", lambda code: (None, None))
    real = v.settings()
    monkeypatch.setattr(v, "settings", lambda: {**real, "multi_engine": "matcha", "matcha_voice": "male_voxcpm_2"})
    calls, fail = [], {"on": False}

    class FakeWorker:
        async def request(self, req):
            calls.append((req["repo"], req.get("lang_code")))
            if fail["on"] and v.is_matcha(req["repo"]):
                raise RuntimeError("espeak missing")
            return {"wav": base64.b64encode(b"RIFF").decode(), "ms": 3}
    monkeypatch.setattr(v, "WORKER", FakeWorker())
    asyncio.run(v.speak("Cześć.", "pl"))
    asyncio.run(v.speak("Hallo.", "de"))
    assert calls == [(v.MATCHA + "#male_voxcpm_2", "pl"), (v.OMNIVOICE, "de")]
    calls.clear()
    fail["on"] = True
    asyncio.run(v.speak("Cześć.", "pl"))
    assert [c[0] for c in calls] == [v.MATCHA + "#male_voxcpm_2", v.OMNIVOICE]


def test_worker_finds_matcha_without_the_skipped_files(tmp_path, monkeypatch):
    from app.services import tts_worker
    d = tmp_path / "hub" / "models--machinekind--Matcha-TTS-PL-Edge-v2"
    snap = d / "snapshots" / "abc123"
    (snap / "female_voxcpm_2").mkdir(parents=True)
    (snap / "female_voxcpm_2" / "voices.json").write_text("{}")
    (snap / "tts.py").write_text("")
    (d / "refs").mkdir()
    (d / "refs" / "main").write_text("abc123")
    monkeypatch.setenv("HF_HUB_CACHE", str(tmp_path / "hub"))
    assert tts_worker._hf_snapshot("machinekind/Matcha-TTS-PL-Edge-v2", "female_voxcpm_2/voices.json") == str(snap)
    import pytest
    with pytest.raises(RuntimeError):
        tts_worker._hf_snapshot("machinekind/Matcha-TTS-PL-Edge-v2", "male_voxcpm_2/voices.json")



def test_choose_the_voice_to_copy_and_own_sample(vc, tmp_path, monkeypatch):
    """OmniVoice and Higgs copy a voice: the best macOS voice, another one the user
    picks, or the user's own recording (never deleted except on their click)."""
    import wave
    from app.services import voice as v
    monkeypatch.setattr(v, "REF_DIR", tmp_path / "refs")
    monkeypatch.setattr(v, "_BAD_REF", {})
    monkeypatch.setattr(v, "say_voices", lambda loc: [{"name": "Zosia (Enhanced)", "quality": "enhanced"},
                                                      {"name": "Krzysztof", "quality": "standard"}])
    monkeypatch.setattr(v.sys, "platform", "darwin")
    made = []

    def fake_clip(code, name, path):
        made.append(name)
        path.parent.mkdir(parents=True, exist_ok=True)
        with wave.open(str(path), "wb") as w:
            w.setnchannels(1); w.setsampwidth(2); w.setframerate(24000); w.writeframes(b"\0\0" * 48000)
        return str(path)
    monkeypatch.setattr(v, "_say_clip", fake_clip)
    r = vc.get("/api/v1/ai/voice/speech/refs/pl", headers=HEADERS).json()
    assert r["choice"] == "auto" and [x["id"] for x in r["voices"]] == ["say:Zosia (Enhanced)", "say:Krzysztof"]
    assert v.ref_for("pl")[0].endswith("ref-pl.wav") and made == ["Zosia (Enhanced)"]
    assert vc.put("/api/v1/ai/voice/speech/refs/pl", headers=HEADERS, json={"choice": "say:Krzysztof"}).json()["choice"] == "say:Krzysztof"
    path, text = v.ref_for("pl")
    assert path.endswith("ref-pl-Krzysztof.wav") and text == v.REF_TEXT["pl"]
    assert vc.put("/api/v1/ai/voice/speech/refs/pl", headers=HEADERS, json={"choice": "say:Nobody"}).status_code == 422
    assert vc.put("/api/v1/ai/voice/speech/refs/pl", headers=HEADERS, json={"choice": "own"}).status_code == 409
    # own sample: too short is refused, a good one is used with the words that were read
    import io
    def wav(seconds):
        buf = io.BytesIO()
        with wave.open(buf, "wb") as w:
            w.setnchannels(1); w.setsampwidth(2); w.setframerate(16000); w.writeframes(b"\0\0" * int(16000 * seconds))
        return buf.getvalue()
    monkeypatch.setattr(v.sys, "platform", "linux")       # no afconvert here: WAV kept as is
    assert vc.post("/api/v1/ai/voice/speech/refs/pl/own", headers=HEADERS, content=wav(1)).status_code == 422
    r = vc.post("/api/v1/ai/voice/speech/refs/pl/own?text=Dzie%C5%84%20dobry", headers=HEADERS, content=wav(6)).json()
    assert r["choice"] == "own" and r["own"]["text"] == "Dzień dobry"
    path, text = v.ref_for("pl")
    assert "own-pl-" in path and text == "Dzień dobry"
    v.drop_ref("pl")                                       # a failure never deletes the user's recording
    assert (tmp_path / "refs" / path.split("/")[-1]).exists()
    r = vc.delete("/api/v1/ai/voice/speech/refs/pl/own", headers=HEADERS).json()
    assert r["choice"] == "auto" and r["own"] is None and not list((tmp_path / "refs").glob("own-*"))



def test_copy_a_natural_synthetic_voice(vc, tmp_path, monkeypatch):
    """Polish can copy Matcha's natural voices (no real person, CC BY-SA) instead of a macOS voice."""
    import io
    import wave
    from app.services import voice as v
    monkeypatch.setattr(v, "REF_DIR", tmp_path / "refs")
    monkeypatch.setattr(v, "_BAD_REF", {})
    monkeypatch.setattr(v, "say_voices", lambda loc: [])

    def tts(text, code, voice, speed):
        buf = io.BytesIO()
        with wave.open(buf, "wb") as w:
            w.setnchannels(1); w.setsampwidth(2); w.setframerate(22050); w.writeframes(b"\0\1" * 22050 * 4)
        return buf.getvalue()
    monkeypatch.setattr(v, "TTS_ENGINE", tts)
    r = vc.get("/api/v1/ai/voice/speech/refs/pl", headers=HEADERS).json()
    assert [x["id"] for x in r["synthetic"]] == ["synth:matcha:female_voxcpm_2", "synth:matcha:male_voxcpm_2"]
    r = vc.put("/api/v1/ai/voice/speech/refs/pl", headers=HEADERS, json={"choice": "synth:matcha:male_voxcpm_2"}).json()
    assert r["choice"] == "synth:matcha:male_voxcpm_2"
    path, text = v.ref_for("pl")
    assert path.endswith("ref-pl-synth-matcha-male-voxcpm-2.wav") and text == v.REF_TEXT["pl"]


def test_a_failed_voice_is_reported(monkeypatch):
    """Matcha fails -> OmniVoice speaks, and the panel can say why the voice did not change."""
    import asyncio
    import base64
    from app.services import voice as v
    monkeypatch.setattr(v, "tts_installed", lambda: True)
    monkeypatch.setattr(v, "voice_downloaded", lambda code, s=None: True)
    monkeypatch.setattr(v, "model_downloaded", lambda repo, need="config.json": True)
    monkeypatch.setattr(v, "ref_for", lambda code: (None, None))
    monkeypatch.setattr(v, "FALLBACKS", {})
    real = v.settings()
    monkeypatch.setattr(v, "settings", lambda: {**real, "multi_engine": "matcha"})

    class FakeWorker:
        loaded = set()

        async def request(self, req):
            if v.is_matcha(req["repo"]):
                raise RuntimeError("ModuleNotFoundError: No module named 'onnxruntime'")
            return {"wav": base64.b64encode(b"RIFF").decode(), "ms": 5}

        def state(self):
            return {"running": True, "loaded": []}
    monkeypatch.setattr(v, "WORKER", FakeWorker())
    asyncio.run(v.speak("Cześć.", "pl"))
    f = v.natural_status()["fallbacks"]["pl"]
    assert f["engine"] == "Matcha" and "onnxruntime" in f["error"]


def test_matcha_code_copied_out_of_blob_links(tmp_path):
    """HF snapshots are links into blobs/; Matcha's code finds frontend/ via resolve()."""
    from app.services import tts_worker
    repo = tmp_path / "models--m--x"
    blobs, snap = repo / "blobs", repo / "snapshots" / "rev1"
    (snap / "frontend").mkdir(parents=True); blobs.mkdir()
    for rel, body in {"tts.py": "from pathlib import Path\nHERE = Path(__file__).resolve().parent\n",
                      "frontend/text.py": "X = 1\n", "frontend/english_words.txt": "hello\n"}.items():
        b = blobs / rel.replace("/", "_")
        b.write_text(body)
        (snap / rel).symlink_to(b)
    code = tts_worker._matcha_code(str(snap))
    assert not (repo / "laios-code" / "rev1" / "tts.py").is_symlink()
    assert (repo / "laios-code" / "rev1" / "frontend" / "text.py").read_text() == "X = 1\n"
    assert code.endswith("laios-code/rev1")
