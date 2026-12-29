"""Voice: speech to text with Whisper and natural voices, all on this Mac.

The browser records the microphone, turns it into 16 kHz mono WAV and
posts it here; mlx-whisper turns it into text on the Mac's GPU. Nothing
is sent anywhere.

Answers are read aloud either with the macOS system voices (the browser's
speechSynthesis) or with natural neural voices (mlx-audio: Kokoro for
English, OmniVoice for Polish and 21 other languages). The neural voices run in
their own worker process with its own virtual environment (data/tts-venv),
see tts_worker.py, and keep the models loaded while a conversation goes on.

Both are optional: the mic button / Talk mode offer one-click installs.
"""
import asyncio
import importlib.util
import io
import json
import logging
import os
import platform
import shutil
import subprocess
import sys
import time
import wave
from pathlib import Path

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import BaseModel, ConfigDict, Field

from app.core.config import DATA_DIR
from app.services import audit_log
from app.services.model_operations import authorize

SETTINGS_FILE = DATA_DIR / "voice-settings.json"
MODELS = {
    "mlx-community/whisper-large-v3-turbo": "Best (large v3 turbo, 1.6 GB)",
    "mlx-community/whisper-small-mlx": "Fast (small, 0.5 GB)",
    "mlx-community/whisper-tiny": "Tiny (75 MB, test only)",
}
DEFAULT_MODEL = "mlx-community/whisper-large-v3-turbo"
MAX_AUDIO = 25 * 1024 * 1024        # ~13 min of 16 kHz 16-bit mono
MAX_SECONDS = 600

# ---- natural voices (text to speech) ---------------------------------------------

KOKORO = "mlx-community/Kokoro-82M-bf16"
# OmniVoice (k2-fsa, Apache-2.0): one model, 600+ languages, Polish among the
# best ones; it copies the voice and accent of a short native reference clip.
# Tried before: Gradium Phonon (gated, non-commercial) and Chatterbox
# multilingual (Polish with a Russian-sounding accent).
OMNIVOICE = "mlx-community/OmniVoice-bfloat16"
# Higgs TTS 3 (Boson AI, Qwen3-4B based): very natural and expressive, 100+ languages,
# copies the voice of the same native reference clip. About 9 GB (bf16; quantized
# copies sound clearly worse). Optional: the user downloads it and accepts Boson AI's
# research and non-commercial licence; commercial use needs a licence from Boson AI.
HIGGS = "bosonai/higgs-tts-3-4b"
HIGGS_INFO = {"size_gb": 9.3, "license": "Boson Higgs TTS 3 Research and Non-Commercial License",
              "url": "https://huggingface.co/bosonai/higgs-tts-3-4b"}
# Matcha-TTS PL Edge v2 (machinekind, CC BY-SA 4.0): small ONNX model made only for
# Polish, first sound in about 0.1 s on a CPU. Two voices. Other languages keep OmniVoice.
MATCHA = "machinekind/Matcha-TTS-PL-Edge-v2"
MATCHA_INFO = {"size_gb": 0.5, "license": "CC BY-SA 4.0",
               "url": "https://huggingface.co/machinekind/Matcha-TTS-PL-Edge-v2"}
MATCHA_VOICES = {"female_voxcpm_2": "Woman", "male_voxcpm_2": "Man"}
DEFAULT_MATCHA_VOICE = "female_voxcpm_2"
MATCHA_PACKAGES = ["onnxruntime", "wordfreq"]
REPOS = {"kokoro": KOKORO, "omnivoice": OMNIVOICE, "higgs": HIGGS, "matcha": MATCHA}
SHORT = {"kokoro": "Kokoro", "omnivoice": "OmniVoice", "higgs": "Higgs", "matcha": "Matcha"}
MULTI_ENGINES = {"omnivoice": "OmniVoice (default, about 2 GB, free to use)",
                 "higgs": "Higgs TTS 3 4B (most natural, about 9 GB, non-commercial licence)",
                 "matcha": "Matcha-TTS PL for Polish (fastest, about 0.5 GB), OmniVoice for the rest"}
# language -> engine
NATURAL = {"en": {"engine": "kokoro", "label": "English (Kokoro)"}}
for _code, _name in (("pl", "Polish"), ("de", "German"), ("fr", "French"), ("es", "Spanish"),
                     ("it", "Italian"), ("pt", "Portuguese"), ("nl", "Dutch"), ("sv", "Swedish"),
                     ("no", "Norwegian"), ("fi", "Finnish"), ("da", "Danish"), ("ru", "Russian"),
                     ("tr", "Turkish"), ("el", "Greek"), ("ar", "Arabic"), ("he", "Hebrew"),
                     ("hi", "Hindi"), ("ja", "Japanese"), ("ko", "Korean"), ("zh", "Chinese"),
                     ("ms", "Malay"), ("sw", "Swahili")):
    NATURAL[_code] = {"engine": "omnivoice", "label": f"{_name} (OmniVoice)"}
EN_ENGINES = {"kokoro": "Kokoro (best for English, 11 voices, fastest)", "omnivoice": "OmniVoice (same engine as the other languages)",
              "higgs": "Higgs TTS 3 (most natural, non-commercial licence)"}
# macOS voice locale per language, for the reference clip OmniVoice copies
SAY_LOCALE = {"en": "en_US", "pl": "pl_PL", "de": "de_DE", "fr": "fr_FR", "es": "es_ES", "it": "it_IT", "pt": "pt_PT",
              "nl": "nl_NL", "sv": "sv_SE", "no": "nb_NO", "fi": "fi_FI", "da": "da_DK", "ru": "ru_RU",
              "tr": "tr_TR", "el": "el_GR", "ar": "ar_001", "he": "he_IL", "hi": "hi_IN", "ja": "ja_JP",
              "ko": "ko_KR", "zh": "zh_CN", "ms": "ms_MY"}
REF_TEXT = {
    "en": "Hello there. I speak calmly and clearly, just like in a normal conversation over coffee. Ask me anything you like.",
    "pl": "Dzień dobry. Mówię spokojnie i wyraźnie, tak jak w zwykłej rozmowie przy kawie. Zapytaj mnie, o co tylko chcesz.",
    "de": "Guten Tag. Ich spreche ruhig und deutlich, so wie in einem ganz normalen Gespräch. Frag mich, was du willst.",
    "fr": "Bonjour. Je parle calmement et clairement, comme dans une conversation de tous les jours. Demande-moi ce que tu veux.",
    "es": "Buenos días. Hablo con calma y claridad, como en una conversación normal. Pregúntame lo que quieras.",
    "it": "Buongiorno. Parlo con calma e chiarezza, come in una normale conversazione. Chiedimi quello che vuoi.",
}
DEFAULT_LANGUAGES = ["en", "pl"]
EN_VOICES = {
    "af_heart": "Heart (US, woman)", "af_bella": "Bella (US, woman)", "af_nova": "Nova (US, woman)",
    "af_sky": "Sky (US, woman)", "am_michael": "Michael (US, man)", "am_adam": "Adam (US, man)",
    "am_echo": "Echo (US, man)", "bf_emma": "Emma (UK, woman)", "bf_alice": "Alice (UK, woman)",
    "bm_george": "George (UK, man)", "bm_daniel": "Daniel (UK, man)",
}
DEFAULT_EN_VOICE = "af_heart"
TTS_DIR = DATA_DIR / "tts-venv"
MAX_SPEAK = 800            # characters per request: the browser sends sentence by sentence

ENGINE = None        # tests: callable(np array or list, model, language) -> {"text", "language"}
_lock = asyncio.Lock()
JOB = {"state": "idle", "step": "", "error": None, "log": [], "started": None, "finished": None}
TTS_JOB = {"state": "idle", "step": "", "error": None, "log": [], "started": None, "finished": None}
TTS_ENGINE = None    # tests: callable(text, lang, voice, speed) -> WAV bytes


def _raw():
    try:
        raw = json.loads(SETTINGS_FILE.read_text())
        return raw if isinstance(raw, dict) else {}
    except (OSError, ValueError):
        return {}


def settings():
    raw = _raw()
    model = raw.get("model") if raw.get("model") in MODELS else DEFAULT_MODEL
    lang = raw.get("language") if isinstance(raw.get("language"), str) and len(raw.get("language")) <= 5 else ""
    speech = raw.get("speech") if raw.get("speech") in ("natural", "system") else "natural"
    en_voice = raw.get("en_voice") if raw.get("en_voice") in EN_VOICES else DEFAULT_EN_VOICE
    try:
        speed = min(1.4, max(0.7, float(raw.get("speed", 1.0))))
    except (TypeError, ValueError):
        speed = 1.0
    licensed = bool(raw.get("higgs_license"))
    en_engine = raw.get("en_engine") if raw.get("en_engine") in EN_ENGINES else "kokoro"
    multi = raw.get("multi_engine") if raw.get("multi_engine") in MULTI_ENGINES else "omnivoice"
    matcha_voice = raw.get("matcha_voice") if raw.get("matcha_voice") in MATCHA_VOICES else DEFAULT_MATCHA_VOICE
    if not licensed:      # Higgs only after the user accepted its licence
        en_engine = "kokoro" if en_engine == "higgs" else en_engine
        multi = "omnivoice" if multi == "higgs" else multi
    langs = [x for x in raw.get("languages") or DEFAULT_LANGUAGES if x in NATURAL]
    if "en" not in langs:
        langs.insert(0, "en")
    return {"model": model, "language": lang, "speech": speech, "en_voice": en_voice,
            "speed": round(speed, 2), "languages": langs, "en_engine": en_engine,
            "multi_engine": multi, "matcha_voice": matcha_voice,
            "ref_voices": raw.get("ref_voices") if isinstance(raw.get("ref_voices"), dict) else {},
            "own_refs": raw.get("own_refs") if isinstance(raw.get("own_refs"), dict) else {},
            "higgs_license": raw.get("higgs_license") if licensed else None}


def save_settings(s):
    SETTINGS_FILE.parent.mkdir(parents=True, exist_ok=True)
    merged = {**_raw(), **s}
    SETTINGS_FILE.write_text(json.dumps(merged, indent=1))


def supported():
    return sys.platform == "darwin" and platform.machine() == "arm64"


def installed():
    return ENGINE is not None or importlib.util.find_spec("mlx_whisper") is not None


def _hf_cache():
    base = os.environ.get("HF_HUB_CACHE") or os.path.join(
        os.environ.get("HF_HOME") or os.path.expanduser("~/.cache/huggingface"), "hub")
    return Path(base)


def model_downloaded(model, need="config.json"):
    """A complete download: some snapshot holds the config (a half-finished or
    refused download leaves an empty or partial snapshot folder)."""
    if "#" in model:                     # Matcha: "repo#voice" -> that voice's folder
        model, voice = model.split("#", 1)
        need = f"{voice}/voices.json"
    d = _hf_cache() / ("models--" + model.replace("/", "--")) / "snapshots"
    try:
        return any((snap / need).exists() for snap in d.iterdir())
    except OSError:
        return False


def engine_for(code, s=None):
    s = s or settings()
    if code == "en":
        return s["en_engine"]
    multi = s.get("multi_engine") or NATURAL[code]["engine"]
    if multi == "matcha" and code != "pl":       # Matcha speaks only Polish
        return "omnivoice"
    return multi


def repo_for(code, s=None):
    s = s or settings()
    engine = engine_for(code, s)
    if engine == "matcha":
        return f"{MATCHA}#{s.get('matcha_voice') or DEFAULT_MATCHA_VOICE}"
    return REPOS[engine]


def is_matcha(repo):
    return str(repo or "").startswith(MATCHA)


def hf_folder(repo):
    return _hf_cache() / ("models--" + repo.split("#")[0].replace("/", "--"))


def remove_model(repo):
    """Delete one downloaded model from the Hugging Face cache. Only ever called
    when the user clicks Remove; the app never deletes models on its own."""
    import shutil
    d = hf_folder(repo)
    if not d.exists():
        return False
    WORKER.kill()
    shutil.rmtree(d, ignore_errors=True)
    return not d.exists()


def voice_downloaded(code, s=None):
    return model_downloaded(repo_for(code, s))


def status():
    s = settings()
    ready = installed() and (ENGINE is not None or model_downloaded(s["model"]))
    return {"supported": supported() or ENGINE is not None, "installed": installed(),
            "model": s["model"], "models": MODELS, "language": s["language"],
            "model_downloaded": ENGINE is not None or model_downloaded(s["model"]),
            "ready": ready, "job": {k: v for k, v in JOB.items() if k != "log"},
            "log": JOB["log"][-12:], "speech": natural_status(s)}


# ---- audio ---------------------------------------------------------------------

def read_wav(data):
    """16-bit PCM WAV -> (list-like float samples at 16 kHz, seconds)."""
    try:
        with wave.open(io.BytesIO(data)) as w:
            if w.getsampwidth() != 2:
                raise ValueError("16-bit audio expected")
            rate, ch, n = w.getframerate(), w.getnchannels(), w.getnframes()
            frames = w.readframes(n)
    except (wave.Error, EOFError) as exc:
        raise ValueError(f"not a WAV recording: {exc}")
    try:
        import numpy as np
    except ImportError:          # only without mlx-whisper (tests): plain floats
        import array
        a = array.array("h")
        a.frombytes(frames)
        if sys.byteorder == "big":
            a.byteswap()
        samples = [x / 32768.0 for x in a[::ch]]
        return samples, len(samples) / rate
    a = np.frombuffer(frames, dtype="<i2").astype(np.float32) / 32768.0
    if ch > 1:
        a = a.reshape(-1, ch).mean(axis=1)
    if rate != 16000:
        idx = np.arange(0, len(a), rate / 16000.0)
        a = np.interp(idx, np.arange(len(a)), a).astype(np.float32)
    return a, len(a) / 16000.0


def _transcribe_sync(audio, model, language):
    if ENGINE is not None:
        return ENGINE(audio, model, language)
    import mlx_whisper
    kw = {"path_or_hf_repo": model, "condition_on_previous_text": False}
    if language:
        kw["language"] = language
    out = mlx_whisper.transcribe(audio, **kw)
    _clear_mlx_cache()
    return {"text": (out.get("text") or "").strip(), "language": out.get("language")}


# ---- memory: speech recognition is unloaded when nobody talks ------------------------

WHISPER_IDLE = 600            # seconds
_last_heard = {"at": 0.0}
_unloader = {"task": None}


def _clear_mlx_cache():
    """MLX keeps freed GPU buffers for reuse; give them back to the system."""
    try:
        import mlx.core as mx
        (getattr(mx, "clear_cache", None) or mx.metal.clear_cache)()
    except Exception:  # noqa: BLE001
        pass


def whisper_loaded():
    mod = sys.modules.get("mlx_whisper.transcribe")
    holder = getattr(mod, "ModelHolder", None) if mod else None
    return bool(holder is not None and getattr(holder, "model", None) is not None)


def unload_whisper():
    mod = sys.modules.get("mlx_whisper.transcribe")
    holder = getattr(mod, "ModelHolder", None) if mod else None
    if holder is None or getattr(holder, "model", None) is None:
        return False
    holder.model = None
    holder.model_path = None
    import gc
    gc.collect()
    _clear_mlx_cache()
    log.info("speech recognition model unloaded (idle)")
    return True


def _schedule_unload():
    _last_heard["at"] = time.monotonic()
    if _unloader["task"] is not None and not _unloader["task"].done():
        return

    async def watch():
        while True:
            await asyncio.sleep(max(5.0, WHISPER_IDLE - (time.monotonic() - _last_heard["at"])))
            if time.monotonic() - _last_heard["at"] >= WHISPER_IDLE:
                async with _lock:
                    await asyncio.to_thread(unload_whisper)
                return
    try:
        _unloader["task"] = asyncio.get_running_loop().create_task(watch())
    except RuntimeError:
        pass


async def free_memory():
    """Frees the voice models now (they load again on the next use)."""
    async with _lock:
        whisper = await asyncio.to_thread(unload_whisper)
    voice_worker = WORKER.alive()
    WORKER.kill()
    return {"speech_recognition": whisper, "natural_voices": voice_worker}


# Whisper likes to "hear" these in silence or noise
HALLUCINATIONS = {"thank you.", "thanks for watching!", "dziękuję.", "dziękuję za uwagę.",
                  "napisy stworzone przez społeczność amara.org", "you", "."}


async def transcribe(data, language=None):
    """data: a WAV recording, or an Ogg Opus voice message (Telegram)."""
    if not installed():
        raise HTTPException(409, "Voice input is not installed yet")
    try:
        if data[:4] == b"OggS":
            from app.services import voice_formats
            data = await asyncio.to_thread(voice_formats.ogg_to_wav, data)
        audio, seconds = await asyncio.to_thread(read_wav, data)
    except (ValueError, ImportError) as exc:
        raise HTTPException(422, str(exc))
    if seconds > MAX_SECONDS:
        raise HTTPException(413, "Recording too long (max 10 minutes)")
    if seconds < 0.25:
        return {"text": "", "language": None, "seconds": round(seconds, 2), "took": 0}
    s = settings()
    started = time.monotonic()
    async with _lock:
        try:
            out = await asyncio.to_thread(_transcribe_sync, audio, s["model"], language or s["language"] or None)
        except Exception as exc:  # noqa: BLE001
            raise HTTPException(502, f"Whisper failed: {exc}"[:300])
        finally:
            _schedule_unload()
    text = (out.get("text") or "").strip()
    if text.lower() in HALLUCINATIONS:
        text = ""
    return {"text": text, "language": out.get("language"), "seconds": round(seconds, 2),
            "took": round(time.monotonic() - started, 2)}


# ---- install -------------------------------------------------------------------

def _uv():
    for p in (shutil.which("uv"), os.path.expanduser("~/.local/bin/uv"), "/opt/homebrew/bin/uv"):
        if p and os.path.exists(p):
            return p
    return None


def target_python():
    """The app's own virtual environment. The background service runs the
    real Python with the venv's site-packages on PYTHONPATH, so look there."""
    if sys.prefix != sys.base_prefix:
        return sys.executable
    for entry in sys.path:
        p = Path(entry)
        if p.name == "site-packages" and len(p.parents) >= 3:
            py = p.parents[2] / "bin" / "python"
            if (p.parents[2] / "pyvenv.cfg").exists() and py.exists():
                return str(py)
    return sys.executable


def install_commands():
    py = target_python()
    uv = _uv()
    if uv:
        return [[uv, "pip", "install", "--python", py, "mlx-whisper"]]
    return [[py, "-m", "pip", "install", "mlx-whisper"]]


def _log(line, job=None):
    job = JOB if job is None else job
    job["log"].append(line[-300:])
    del job["log"][:-200]


def _install_sync(model):
    JOB.update(state="running", step="Installing Whisper (mlx-whisper)", error=None, log=[],
               started=time.time(), finished=None)
    try:
        if not installed():
            for cmd in install_commands():
                _log("$ " + " ".join(Path(c).name if i == 0 else c for i, c in enumerate(cmd)))
                p = subprocess.run(cmd, capture_output=True, text=True, timeout=900)
                for line in (p.stdout + p.stderr).splitlines()[-20:]:
                    _log(line)
                if p.returncode != 0:
                    raise RuntimeError("installing mlx-whisper failed")
            importlib.invalidate_caches()
        JOB["step"] = f"Downloading the speech model ({MODELS.get(model, model)})"
        code = ("import sys\nfrom huggingface_hub import snapshot_download\n"
                "print(snapshot_download(sys.argv[1]))")
        p = subprocess.run([target_python(), "-c", code, model], capture_output=True, text=True, timeout=3600)
        for line in (p.stdout + p.stderr).splitlines()[-6:]:
            _log(line)
        if p.returncode != 0:
            raise RuntimeError("downloading the speech model failed")
        JOB.update(state="done", step="Voice input is ready")
    except (OSError, subprocess.SubprocessError, RuntimeError) as exc:
        JOB.update(state="failed", error=str(exc))
    finally:
        JOB["finished"] = time.time()


# ---- Higgs TTS 3 (optional) --------------------------------------------------------

HIGGS_TEST = {"pl": "Dzień dobry, tu Higgs. Tak brzmię po polsku.", "en": "Hello, this is Higgs. This is how I sound."}


def _higgs_install_sync():
    job = TTS_JOB
    job.update(state="running", step="Updating the voice engine for Higgs (mlx-audio)", error=None, log=[],
               started=time.time(), finished=None)
    try:
        vpy = str(tts_python())
        uv = _uv()
        cmd = [uv, "pip", "install", "--python", vpy, "-U", "mlx-audio"] if uv else [vpy, "-m", "pip", "install", "-U", "mlx-audio"]
        if not _run(cmd, job, 1800):
            raise RuntimeError("updating mlx-audio failed")
        _run(tts_cleanup_command(vpy), job, 300)
        WORKER.kill()                        # the next request loads the new engine
        job["step"] = f"Downloading Higgs TTS 3 (about {HIGGS_INFO['size_gb']} GB, this takes a while)"
        code = ("import sys\nfrom huggingface_hub import snapshot_download\n"
                "print(snapshot_download(sys.argv[1]))")
        if not (_run([vpy, "-c", code, HIGGS], job, 7200) and model_downloaded(HIGGS)):
            raise RuntimeError("downloading Higgs TTS 3 failed. If Hugging Face asks to accept the licence, open "
                               + HIGGS_INFO["url"] + ", accept it and sign in once with `hf auth login`, then try again")
        job["step"] = "Testing Higgs in Polish"
        lang = "pl" if "pl" in settings()["languages"] else "en"
        ref, ref_text = ref_for(lang)
        req = json.dumps({"op": "speak", "repo": HIGGS, "text": HIGGS_TEST[lang], "lang_code": lang,
                          "ref": ref, "ref_text": ref_text if ref else None})
        env = {k: v for k, v in os.environ.items() if not k.startswith("PYTHON")}
        env["HF_HUB_OFFLINE"] = "1"
        p = subprocess.run([vpy, str(Path(__file__).with_name("tts_worker.py"))], input=req + "\n",
                           capture_output=True, text=True, timeout=900, env=env, cwd=str(DATA_DIR))
        answers = [json.loads(x) for x in p.stdout.splitlines() if x.startswith("{")]
        test = answers[-1] if answers else {}
        if not test.get("wav"):
            for line in (p.stderr.splitlines()[-8:] + [str(test.get("error") or "")]):
                _log(line, job)
            raise RuntimeError("Higgs did not speak: " + str(test.get("error") or "no answer")[:200])
        save_settings({"multi_engine": "higgs"})
        job.update(state="done", step=f"Higgs TTS 3 is ready and now speaks the languages other than English "
                                      f"(test sentence took {test.get('ms')} ms). OmniVoice stays as the fallback.")
    except (OSError, subprocess.SubprocessError, RuntimeError, ValueError) as exc:
        job.update(state="failed", error=str(exc))
    finally:
        job["finished"] = time.time()


def _omnivoice_install_sync():
    """Download only OmniVoice (the engine and Kokoro are already there)."""
    job = TTS_JOB
    job.update(state="running", step="Downloading OmniVoice (about 2 GB)", error=None, log=[],
               started=time.time(), finished=None)
    try:
        code = ("import sys\nfrom huggingface_hub import snapshot_download\n"
                "print(snapshot_download(sys.argv[1]))")
        if not (_run([str(tts_python()), "-c", code, OMNIVOICE], job, 3600) and model_downloaded(OMNIVOICE)):
            raise RuntimeError("downloading OmniVoice failed")
        job.update(state="done", step="OmniVoice is ready")
    except (OSError, subprocess.SubprocessError, RuntimeError) as exc:
        job.update(state="failed", error=str(exc))
    finally:
        job["finished"] = time.time()


# ---- Matcha-TTS PL (optional, fast Polish) ------------------------------------------

MATCHA_TEST = "Dzień dobry, tu Matcha. Mówię po polsku i odpowiadam bardzo szybko."


def matcha_downloaded():
    return all(model_downloaded(f"{MATCHA}#{v}") for v in MATCHA_VOICES)


def _matcha_install_sync():
    job = TTS_JOB
    job.update(state="running", step="Installing the Matcha runtime (onnxruntime, about 40 MB)", error=None, log=[],
               started=time.time(), finished=None)
    try:
        vpy = str(tts_python())
        uv = _uv()
        cmd = [uv, "pip", "install", "--python", vpy, *MATCHA_PACKAGES] if uv \
            else [vpy, "-m", "pip", "install", *MATCHA_PACKAGES]
        if not _run(cmd, job, 1800):
            raise RuntimeError("installing onnxruntime failed")
        job["step"] = f"Downloading Matcha-TTS PL (two voices, about {MATCHA_INFO['size_gb']} GB)"
        code = ("import sys\nfrom huggingface_hub import snapshot_download\n"
                "print(snapshot_download(sys.argv[1], ignore_patterns=['*/pytorch/*', '*/samples/*', '*.wav', '*.mp3']))")
        if not (_run([vpy, "-c", code, MATCHA], job, 3600) and matcha_downloaded()):
            raise RuntimeError("downloading Matcha-TTS PL failed")
        WORKER.kill()
        job["step"] = "Testing Matcha in Polish"
        req = json.dumps({"op": "speak", "repo": f"{MATCHA}#{settings()['matcha_voice']}", "text": MATCHA_TEST,
                          "lang_code": "pl"})
        env = {k: v for k, v in os.environ.items() if not k.startswith("PYTHON")}
        env["HF_HUB_OFFLINE"] = "1"
        p = subprocess.run([vpy, str(Path(__file__).with_name("tts_worker.py"))], input=req + "\n",
                           capture_output=True, text=True, timeout=600, env=env, cwd=str(DATA_DIR))
        answers = [json.loads(x) for x in p.stdout.splitlines() if x.startswith("{")]
        test = answers[-1] if answers else {}
        if not test.get("wav"):
            for line in (p.stderr.splitlines()[-8:] + [str(test.get("error") or "")]):
                _log(line, job)
            raise RuntimeError("Matcha did not speak: " + str(test.get("error") or "no answer")[:200])
        save_settings({"multi_engine": "matcha"})
        job.update(state="done", step=f"Matcha-TTS PL is ready and now speaks Polish (test sentence took "
                                      f"{test.get('ms')} ms). Other languages keep OmniVoice.")
    except (OSError, subprocess.SubprocessError, RuntimeError, ValueError) as exc:
        job.update(state="failed", error=str(exc))
    finally:
        job["finished"] = time.time()


# ---- natural voices: worker, speaking, install ---------------------------------

def tts_python():
    return TTS_DIR / "bin" / "python"


def tts_installed():
    return TTS_ENGINE is not None or (tts_python().exists() and (TTS_DIR / "ready.json").exists())


def natural_status(s=None):
    s = s or settings()
    langs = {code: {"label": f"{v['label'].split(' (')[0]} ({SHORT[engine_for(code, s)]})",
                    "chosen": code in s["languages"],
                    "downloaded": TTS_ENGINE is not None or voice_downloaded(code, s)}
             for code, v in NATURAL.items()}
    installed = tts_installed()
    return {"mode": s["speech"], "installed": installed, "supported": supported() or TTS_ENGINE is not None,
            "active": installed and s["speech"] == "natural",
            "en_voice": s["en_voice"], "en_voices": EN_VOICES, "en_engine": s["en_engine"], "en_engines": EN_ENGINES, "speed": s["speed"], "languages": langs,
            "multi_engine": s["multi_engine"], "multi_engines": MULTI_ENGINES,
            "higgs": {**HIGGS_INFO, "licensed": bool(s["higgs_license"]),
                      "downloaded": TTS_ENGINE is not None or model_downloaded(HIGGS)},
            "matcha": {**MATCHA_INFO, "voice": s["matcha_voice"], "voices": MATCHA_VOICES,
                       "downloaded": TTS_ENGINE is not None or matcha_downloaded()},
            "job": {k: v for k, v in TTS_JOB.items() if k != "log"}, "log": TTS_JOB["log"][-12:],
            "worker": WORKER.state(),
            "fallbacks": {c: {**f, "engine": SHORT.get(f["engine"], f["engine"])} for c, f in FALLBACKS.items()
                          if time.time() - f["at"] < 3600}}


class Worker:
    """One long-lived tts_worker.py process; requests go one at a time."""

    def __init__(self):
        self.proc = None
        self.lock = asyncio.Lock()
        self.loaded = set()

    def alive(self):
        return self.proc is not None and self.proc.returncode is None

    def state(self):
        return {"running": self.alive(), "loaded": sorted(self.loaded)}

    async def _start(self):
        env = {k: v for k, v in os.environ.items() if not k.startswith("PYTHON")}
        env["HF_HUB_OFFLINE"] = "1"          # models were downloaded at install; never fetch while talking
        env["TOKENIZERS_PARALLELISM"] = "false"
        DATA_DIR.mkdir(parents=True, exist_ok=True)
        err = open(DATA_DIR / "tts-worker.log", "ab")
        try:
            self.proc = await asyncio.create_subprocess_exec(
                str(tts_python()), str(Path(__file__).with_name("tts_worker.py")),
                stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE, stderr=err,
                env=env, cwd=str(DATA_DIR), limit=64 * 1024 * 1024)
        finally:
            err.close()
        self.loaded = set()
        try:
            await asyncio.wait_for(self.proc.stdout.readline(), 90)
        except asyncio.TimeoutError:
            self.kill()
            raise RuntimeError("The voice engine did not start")

    def kill(self):
        if self.alive():
            try:
                self.proc.kill()
            except ProcessLookupError:
                pass
        self.proc = None
        self.loaded = set()

    async def request(self, req, timeout=120):
        async with self.lock:
            for attempt in (1, 2):
                if not self.alive():
                    await self._start()
                try:
                    self.proc.stdin.write((json.dumps(req) + "\n").encode())
                    await self.proc.stdin.drain()
                    line = await asyncio.wait_for(self.proc.stdout.readline(), timeout)
                except asyncio.TimeoutError:
                    self.kill()
                    raise RuntimeError("The voice took too long")
                except (BrokenPipeError, ConnectionResetError):
                    line = b""
                if line:
                    break
                self.kill()            # it quit (idle timeout or crash): start again once
                if attempt == 2:
                    raise RuntimeError("The voice engine stopped (see data/tts-worker.log)")
            out = json.loads(line)
            if not out.get("ok"):
                self.kill()            # half-imported libraries: start clean next time
                raise RuntimeError(out.get("error") or "The voice failed")
            if out.get("loaded") is not None:
                self.loaded = set(out["loaded"])      # the worker keeps only the voices in use
            elif req.get("repo"):
                self.loaded.add(req["repo"])
            return out


WORKER = Worker()
log = logging.getLogger(__name__)


def lang_code_of(lang):
    return (lang or "en").strip().lower().replace("_", "-").split("-")[0][:3] or "en"


def clean_text(text):
    return " ".join(str(text or "").split())[:MAX_SPEAK]


async def speak(text, lang, voice=None, speed=None, engine=None):
    """-> (WAV bytes, milliseconds). 404 = no natural voice: use the system voice."""
    s = settings()
    code = lang_code_of(lang)
    if engine in REPOS and (engine != "higgs" or s["higgs_license"]):
        # the Test buttons try an engine before saving it
        if code == "en" and engine in EN_ENGINES:
            s = {**s, "en_engine": engine}
        elif code != "en" and engine in MULTI_ENGINES and (engine != "matcha" or code == "pl"):
            s = {**s, "multi_engine": engine}
    if code not in NATURAL:
        raise HTTPException(404, "No natural voice for this language")
    text = clean_text(text)
    if not text:
        raise HTTPException(422, "Nothing to say")
    if code == "en":
        voice = voice if voice in EN_VOICES else s["en_voice"]
    else:
        voice = None
    try:
        speed = min(1.4, max(0.7, float(speed if speed is not None else s["speed"])))
    except (TypeError, ValueError):
        speed = s["speed"]
    started = time.monotonic()
    if TTS_ENGINE is not None:
        return TTS_ENGINE(text, code, voice, speed), int((time.monotonic() - started) * 1000)
    if not tts_installed():
        raise HTTPException(409, "Natural voices are not installed yet")
    if not voice_downloaded(code, s):
        raise HTTPException(404, f"The {NATURAL[code]['label']} voice is not downloaded")
    repo = repo_for(code, s)
    req = {"op": "speak", "repo": repo, "text": text, "speed": speed}
    if repo == KOKORO:
        req.update(voice=voice, lang_code="b" if voice.startswith("b") else "a")
    elif is_matcha(repo):
        req.update(lang_code=code)
    else:
        ref, ref_text = await asyncio.to_thread(ref_for, code)
        req.update(lang_code=code, ref=ref, ref_text=ref_text if ref else None)
    try:
        out = await WORKER.request(req)
        FALLBACKS.pop(code, None)
    except RuntimeError as exc:
        FALLBACKS[code] = {"engine": engine_for(code, s), "error": str(exc)[:400], "at": time.time()}
        try:
            (DATA_DIR / "voice-fallbacks.json").write_text(json.dumps(FALLBACKS, indent=1))
        except OSError:
            pass
        out = await _omnivoice_fallback(req, code, s, voice, exc)
    import base64
    return base64.b64decode(out["wav"]), int(out.get("ms") or (time.monotonic() - started) * 1000)


# language -> the last time its chosen voice failed and another one spoke instead
# (shown in the voice panel, so a silent fallback never looks like "nothing changed")
FALLBACKS = {}


async def _omnivoice_fallback(req, code, s, voice, exc):
    """OmniVoice or Higgs failed (e.g. a broken reference clip gives "[conv] Spatial
    dimensions..."): try again without the clip, Higgs then falls back to OmniVoice,
    English to Kokoro. Never straight to the robotic system voice while a natural one
    can still speak."""
    if req["repo"] not in (OMNIVOICE, HIGGS) and not is_matcha(req["repo"]):
        raise HTTPException(502, str(exc)[:300])
    log.warning("%s failed for %s: %s", req["repo"], code, exc)
    if req.get("ref"):
        drop_ref(code)
        try:
            return await WORKER.request({**req, "ref": None, "ref_text": None})
        except RuntimeError as exc2:
            exc = exc2
    if (req["repo"] == HIGGS or is_matcha(req["repo"])) and model_downloaded(OMNIVOICE):
        ref, ref_text = await asyncio.to_thread(ref_for, code)
        try:
            return await WORKER.request({**req, "repo": OMNIVOICE, "ref": ref,
                                         "ref_text": ref_text if ref else None})
        except RuntimeError as exc3:
            exc = exc3
    if code == "en" and model_downloaded(KOKORO):
        v = voice if voice in EN_VOICES else s["en_voice"]
        try:
            return await WORKER.request({"op": "speak", "repo": KOKORO, "text": req["text"], "speed": req["speed"],
                                         "voice": v, "lang_code": "b" if v.startswith("b") else "a"})
        except RuntimeError as exc3:
            exc = exc3
    raise HTTPException(502, str(exc)[:300])


WARM = {"whisper": 0.0, "tts": 0.0}


async def warm(langs):
    """Load Whisper and the voices before the first sentence (Talk mode opens)."""
    now = time.time()
    if installed() and ENGINE is None and now - WARM["whisper"] > 300 and model_downloaded(settings()["model"]):
        WARM["whisper"] = now
        try:
            import numpy as np
            async with _lock:
                await asyncio.to_thread(_transcribe_sync, np.zeros(8000, dtype=np.float32), settings()["model"], "en")
        except Exception:  # noqa: BLE001
            WARM["whisper"] = 0.0
    s = settings()
    if tts_installed() and TTS_ENGINE is None and s["speech"] == "natural":
        codes = [c for c in dict.fromkeys(langs or s["languages"]) if c in NATURAL and voice_downloaded(c, s)]
        for c in codes:
            if repo_for(c, s) in (OMNIVOICE, HIGGS):
                await asyncio.to_thread(native_ref, c)
        repos = list(dict.fromkeys(repo_for(c, s) for c in codes))
        if repos and (now - WARM["tts"] > 300 or not WORKER.alive() or set(repos) - WORKER.loaded):
            WARM["tts"] = now
            try:
                await WORKER.request({"op": "load", "repos": repos}, timeout=300)
                if KOKORO in repos:      # first sentence compiles the kernels
                    await WORKER.request({"op": "speak", "repo": KOKORO, "text": "Hi.", "voice": s["en_voice"],
                                          "lang_code": "a", "speed": 1.0})
            except RuntimeError:
                WARM["tts"] = 0.0


def _run(cmd, job, timeout=900):
    _log("$ " + " ".join(Path(c).name if i == 0 else str(c) for i, c in enumerate(cmd)), job)
    p = subprocess.run([str(c) for c in cmd], capture_output=True, text=True, timeout=timeout)
    for line in (p.stdout + p.stderr).splitlines()[-15:]:
        _log(line, job)
    return p.returncode == 0


# misaki[en] would also pull spacy-curated-transformers + torch; they are not
# needed (Kokoro uses the small spaCy model) and break with torch >= 2.16
# ("torch.jit has no attribute script") as soon as spaCy loads its plugins.
TTS_PACKAGES = ["mlx-audio", "misaki", "num2words", "phonemizer-fork", "espeakng-loader", "spacy", "pip"]
TTS_UNWANTED = ["spacy-curated-transformers", "curated-transformers", "curated-tokenizers"]


def tts_install_commands(vpy):
    uv = _uv()
    if uv:
        return [[uv, "pip", "install", "--python", vpy, *TTS_PACKAGES]]
    return [[vpy, "-m", "pip", "install", *TTS_PACKAGES]]


def tts_cleanup_command(vpy):
    uv = _uv()
    if uv:
        return [uv, "pip", "uninstall", "--python", vpy, *TTS_UNWANTED]
    return [vpy, "-m", "pip", "uninstall", "-y", *TTS_UNWANTED]


def _tts_install_sync(langs):
    job = TTS_JOB
    job.update(state="running", step="Preparing a separate Python for the voices", error=None, log=[],
               started=time.time(), finished=None)
    try:
        vpy = tts_python()
        if not vpy.exists():
            base = os.path.realpath(target_python())
            uv = _uv()
            cmd = [uv, "venv", "--python", base, TTS_DIR] if uv else [base, "-m", "venv", TTS_DIR]
            if not _run(cmd, job, 300):
                raise RuntimeError("creating the Python environment for the voices failed")
        job["step"] = "Installing the voice engine (mlx-audio, about 500 MB)"
        for cmd in tts_install_commands(str(vpy)):
            if not _run(cmd, job, 1800):
                raise RuntimeError("installing mlx-audio failed")
        _run(tts_cleanup_command(str(vpy)), job, 300)      # also repairs earlier installs
        job["step"] = "Installing the English pronunciation dictionary"
        _run([vpy, "-m", "spacy", "download", "en_core_web_sm"], job, 600)   # misaki would do it later anyway
        code = ("import sys\nfrom huggingface_hub import snapshot_download\n"
                "print(snapshot_download(sys.argv[1]))")
        failed = []
        job["step"] = "Downloading the English voice (Kokoro, 330 MB)"
        if not _run([vpy, "-c", code, KOKORO], job, 3600):
            raise RuntimeError("downloading the English voice failed")
        others = [x for x in langs if x != "en"]
        if others or settings()["en_engine"] == "omnivoice":
            names = ", ".join(NATURAL[x]["label"].split(" ")[0] for x in others) or "English"
            job["step"] = f"Downloading the voice for {names} (OmniVoice, about 2 GB)"
            if not (_run([vpy, "-c", code, OMNIVOICE], job, 3600) and model_downloaded(OMNIVOICE)):
                failed.append(names)
        TTS_DIR.mkdir(parents=True, exist_ok=True)
        (TTS_DIR / "ready.json").write_text(json.dumps({"at": time.time(), "languages": langs}))
        job["step"] = "Testing the English voice"
        req = json.dumps({"op": "speak", "repo": KOKORO, "text": "Hello, I am ready.",
                          "voice": DEFAULT_EN_VOICE, "lang_code": "a"})
        env = {k: v for k, v in os.environ.items() if not k.startswith("PYTHON")}
        p = subprocess.run([str(vpy), str(Path(__file__).with_name("tts_worker.py"))], input=req + "\n",
                           capture_output=True, text=True, timeout=600, env=env, cwd=str(DATA_DIR))
        answers = [json.loads(x) for x in p.stdout.splitlines() if x.startswith("{")]
        test = answers[-1] if answers else {}
        if not test.get("wav"):
            for line in (p.stderr.splitlines()[-8:] + [str(test.get("error") or "")]):
                _log(line, job)
            raise RuntimeError("the English voice did not speak: " + str(test.get("error") or "no answer")[:200])
        done = f"Natural voices are ready (test sentence took {test.get('ms')} ms)"
        if failed:
            done += ". Not downloaded: " + ", ".join(failed)
        job.update(state="done", step=done)
    except (OSError, subprocess.SubprocessError, RuntimeError, ValueError) as exc:
        job.update(state="failed", error=str(exc))
    finally:
        job["finished"] = time.time()
        if WORKER.alive():
            WORKER.kill()          # next sentence starts it again with the new packages


REF_DIR = DATA_DIR / "tts-voices"
OWN_MAX_BYTES = 12 * 1024 * 1024
OWN_MIN_SECONDS, OWN_MAX_SECONDS = 3.0, 30.0


def say_voices(locale):
    """Installed macOS voices for a locale, best first: [{"name", "quality"}]."""
    try:
        out = subprocess.run(["say", "-v", "?"], capture_output=True, text=True, timeout=10).stdout
    except (OSError, subprocess.SubprocessError):
        return []
    import re
    found = []
    for line in out.splitlines():
        m = re.match(r"^(.+?)\s{2,}([A-Za-z]{2,3}[_-][A-Za-z0-9]+)\s", line)
        if m and m.group(2).replace("-", "_").lower() == locale.lower():
            name = m.group(1).strip()
            low = name.lower()
            quality = "premium" if "premium" in low else "enhanced" if "enhanced" in low else "standard"
            found.append({"name": name, "quality": quality})
    rank = {"premium": 0, "enhanced": 1, "standard": 2}
    return sorted(found, key=lambda v: rank[v["quality"]])


def _say_voice(locale):
    """Best installed macOS voice for a locale (Premium > Enhanced > any)."""
    found = say_voices(locale)
    return found[0]["name"] if found else None


def _ref_ok(path):
    """At least one second of audio: an empty clip breaks OmniVoice ("[conv] Spatial dimensions...")."""
    import wave
    try:
        with wave.open(str(path)) as w:
            return w.getnframes() >= w.getframerate() >= 8000
    except (OSError, EOFError, wave.Error):
        return False


def _seconds(path):
    import wave
    try:
        with wave.open(str(path)) as w:
            return w.getnframes() / float(w.getframerate() or 1)
    except (OSError, EOFError, wave.Error):
        return 0.0


def _slug(name):
    import re
    return re.sub(r"[^A-Za-z0-9]+", "-", name).strip("-")[:40] or "voice"


def ref_choice(code, s=None):
    """"auto" (best macOS voice), "say:<macOS voice>" or "own" (the user's recording)."""
    s = s or settings()
    choice = (s.get("ref_voices") or {}).get(code) or "auto"
    if choice == "own" and not own_ref(code, s):
        return "auto"
    return choice


def own_ref(code, s=None):
    s = s or settings()
    own = (s.get("own_refs") or {}).get(code)
    if not isinstance(own, dict) or not own.get("file"):
        return None
    path = REF_DIR / Path(str(own["file"])).name
    return {"path": path, "text": own.get("text") or None} if path.exists() else None


def drop_ref(code):
    """A clip made the voice fail: rebuild a macOS clip next time (never deletes the user's own recording)."""
    if ref_choice(code) != "own":
        for p in REF_DIR.glob(f"ref-{code}*.wav"):
            try:
                p.unlink()
            except OSError:
                pass
    _BAD_REF[code] = time.time()


_BAD_REF = {}


def _say_clip(code, name, path):
    if sys.platform != "darwin":
        return None
    path.parent.mkdir(parents=True, exist_ok=True)
    aiff = path.with_suffix(".aiff")
    text = REF_TEXT.get(code) or REF_TEXT["en"]
    try:
        subprocess.run(["say", "-v", name, "-o", str(aiff), text], check=True, capture_output=True, timeout=60)
        subprocess.run(["afconvert", "-f", "WAVE", "-d", "LEI16@24000", "-c", "1", str(aiff), str(path)],
                       check=True, capture_output=True, timeout=60)
    except (OSError, subprocess.SubprocessError):
        return None
    finally:
        try:
            aiff.unlink()
        except OSError:
            pass
    if path.exists() and not _ref_ok(path):
        path.unlink(missing_ok=True)
    return str(path) if path.exists() else None


def ref_for(code):
    """(clip, its words) that OmniVoice and Higgs copy the voice from. (None, None) -> the
    model's own voice. The default is the best native macOS voice, so Polish sounds Polish;
    the user can pick another macOS voice or record their own sample."""
    if time.time() - _BAD_REF.get(code, 0) < 3600:
        return None, None              # it failed recently: use the model's own voice for a while
    s = settings()
    choice = ref_choice(code, s)
    if choice == "own":
        own = own_ref(code, s)
        if own and _ref_ok(own["path"]):
            return str(own["path"]), own["text"]
        choice = "auto"
    if choice.startswith("synth:"):
        path = synth_path(code, choice[6:])
        if _ref_ok(path):
            return str(path), REF_TEXT.get(code) or REF_TEXT["en"]
        choice = "auto"
    if code not in SAY_LOCALE:
        return None, None
    name = choice[4:] if choice.startswith("say:") else None
    path = REF_DIR / (f"ref-{code}-{_slug(name)}.wav" if name else f"ref-{code}.wav")
    if path.exists():
        if _ref_ok(path):
            return str(path), REF_TEXT.get(code)
        path.unlink(missing_ok=True)
    name = name or _say_voice(SAY_LOCALE[code])
    if not name:
        return None, None
    clip = _say_clip(code, name, path)
    return (clip, REF_TEXT.get(code)) if clip else (None, None)


def native_ref(code):
    return ref_for(code)[0]


# Natural synthetic voices to copy (no real person's voice, licences allow it):
# Matcha's two Polish voices (CC BY-SA 4.0) and Kokoro's English voices (Apache-2.0).
def synth_voices(code):
    out = []
    if code == "pl" and (TTS_ENGINE is not None or matcha_downloaded()):
        out += [{"id": f"synth:matcha:{v}", "name": f"Matcha {label.lower()} (natural, synthetic)"}
                for v, label in MATCHA_VOICES.items()]
    if code == "en" and (TTS_ENGINE is not None or model_downloaded(KOKORO)):
        out += [{"id": f"synth:kokoro:{v}", "name": f"Kokoro {label} (natural, synthetic)"} for v, label in EN_VOICES.items()]
    return out


def synth_path(code, key):
    return REF_DIR / f"ref-{code}-synth-{_slug(key)}.wav"


async def make_synth_ref(code, key):
    """Speak the reference sentence once with Matcha or Kokoro and keep it as the clip."""
    engine, _, v = key.partition(":")
    text = REF_TEXT.get(code) or REF_TEXT["en"]
    if engine == "matcha" and v in MATCHA_VOICES:
        req = {"op": "speak", "repo": f"{MATCHA}#{v}", "text": text, "lang_code": code, "speed": 1.0}
    elif engine == "kokoro" and v in EN_VOICES:
        req = {"op": "speak", "repo": KOKORO, "text": text, "voice": v, "lang_code": "b" if v.startswith("b") else "a", "speed": 1.0}
    else:
        raise HTTPException(422, "Unknown voice")
    import base64
    if TTS_ENGINE is not None:
        wav = TTS_ENGINE(text, code, v, 1.0)
    else:
        try:
            wav = base64.b64decode((await WORKER.request(req, timeout=180))["wav"])
        except RuntimeError as exc:
            raise HTTPException(502, f"Could not make the sample: {exc}"[:300])
    path = synth_path(code, key)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(wav)
    if not _ref_ok(path):
        path.unlink(missing_ok=True)
        raise HTTPException(502, "The sample came out empty")
    return str(path)


def save_own_ref(code, data, text=None):
    """The user's own voice sample (any audio macOS can read) -> 24 kHz mono WAV."""
    REF_DIR.mkdir(parents=True, exist_ok=True)
    stamp = int(time.time())
    raw = REF_DIR / f"upload-{code}-{stamp}.bin"
    path = REF_DIR / f"own-{code}-{stamp}.wav"
    raw.write_bytes(data)
    try:
        if sys.platform == "darwin":
            subprocess.run(["afconvert", "-f", "WAVE", "-d", "LEI16@24000", "-c", "1", str(raw), str(path)],
                           check=True, capture_output=True, timeout=120)
        else:
            path.write_bytes(data)
    except (OSError, subprocess.SubprocessError):
        raise HTTPException(422, "This audio file could not be read. Use WAV, M4A, MP3 or AIFF.")
    finally:
        raw.unlink(missing_ok=True)
    secs = _seconds(path)
    if not _ref_ok(path) or secs < OWN_MIN_SECONDS:
        path.unlink(missing_ok=True)
        raise HTTPException(422, f"The sample is too short ({secs:.1f} s). Record 5 to 15 seconds of calm speech.")
    if secs > OWN_MAX_SECONDS:
        path.unlink(missing_ok=True)
        raise HTTPException(422, f"The sample is too long ({secs:.0f} s). 5 to 15 seconds is best, 30 at most.")
    old = own_ref(code)
    refs = dict(settings().get("own_refs") or {})
    refs[code] = {"file": path.name, "text": (text or "").strip()[:600] or None, "seconds": round(secs, 1),
                  "at": time.strftime("%Y-%m-%dT%H:%M:%S%z")}
    choices = dict(settings().get("ref_voices") or {})
    choices[code] = "own"
    save_settings({"own_refs": refs, "ref_voices": choices})
    if old and old["path"] != path:
        old["path"].unlink(missing_ok=True)       # replaced by the new recording
    _BAD_REF.pop(code, None)
    return refs[code]


# ---- API -----------------------------------------------------------------------

router = APIRouter(prefix="/api/v1/ai/voice", tags=["voice"], dependencies=[Depends(authorize)])


@router.get("")
async def get_voice():
    return status()


@router.post("/transcribe")
async def post_transcribe(request: Request):
    length = int(request.headers.get("content-length") or 0)
    if length > MAX_AUDIO:
        raise HTTPException(413, "Recording too large")
    data = bytearray()
    async for chunk in request.stream():
        data += chunk
        if len(data) > MAX_AUDIO:
            raise HTTPException(413, "Recording too large")
    lang = (request.query_params.get("language") or "").strip()[:5] or None
    return await transcribe(bytes(data), lang)


def _admin(request: Request):
    principal = getattr(request.state, "principal", None) or {}
    if principal.get("role", "admin") != "admin":
        raise HTTPException(403, "Only an admin can install voice input")


class VoiceSettings(BaseModel):
    model_config = ConfigDict(extra="forbid")
    model: str = Field(max_length=120)
    language: str = Field(default="", max_length=5, pattern=r"^[a-z]{0,3}$")


@router.put("")
async def put_voice(body: VoiceSettings, request: Request):
    _admin(request)
    if body.model not in MODELS:
        raise HTTPException(422, "Unknown speech model")
    save_settings({"model": body.model, "language": body.language})
    return status()


@router.post("/install")
async def install(request: Request):
    _admin(request)
    if not supported() and ENGINE is None:
        raise HTTPException(409, "Voice input with Whisper needs a Mac with Apple Silicon")
    if JOB["state"] == "running":
        return status()
    audit_log.record("voice.install", {"model": settings()["model"]})
    asyncio.get_running_loop().run_in_executor(None, _install_sync, settings()["model"])
    await asyncio.sleep(0.05)
    return status()


class SpeechSettings(BaseModel):
    model_config = ConfigDict(extra="forbid")
    mode: str = Field(default="natural", pattern=r"^(natural|system)$")
    en_voice: str = Field(default=DEFAULT_EN_VOICE, max_length=20)
    en_engine: str = Field(default="kokoro", pattern=r"^(kokoro|omnivoice|higgs)$")
    multi_engine: str = Field(default="omnivoice", pattern=r"^(omnivoice|higgs|matcha)$")
    matcha_voice: str = Field(default=DEFAULT_MATCHA_VOICE, pattern=r"^[a-z0-9_]{1,30}$")
    speed: float = Field(default=1.0, ge=0.7, le=1.4)
    languages: list[str] = Field(default_factory=lambda: list(DEFAULT_LANGUAGES), max_length=12)


@router.put("/speech")
async def put_speech(body: SpeechSettings, request: Request):
    _admin(request)
    if body.en_voice not in EN_VOICES:
        raise HTTPException(422, "Unknown English voice")
    bad = [x for x in body.languages if x not in NATURAL]
    if bad:
        raise HTTPException(422, "No natural voice for: " + ", ".join(bad))
    if "higgs" in (body.en_engine, body.multi_engine):
        cur = settings()
        if not cur["higgs_license"] or not (TTS_ENGINE is not None or model_downloaded(HIGGS)):
            raise HTTPException(409, "Download Higgs TTS 3 and accept its licence first")
    if body.matcha_voice not in MATCHA_VOICES:
        raise HTTPException(422, "Unknown Matcha voice")
    if body.multi_engine == "matcha" and not (TTS_ENGINE is not None or matcha_downloaded()):
        raise HTTPException(409, "Download Matcha-TTS PL first")
    save_settings({"speech": body.mode, "en_voice": body.en_voice, "en_engine": body.en_engine,
                   "multi_engine": body.multi_engine, "matcha_voice": body.matcha_voice, "speed": body.speed,
                   "languages": list(dict.fromkeys(["en", *body.languages]))})
    return status()


@router.post("/speech/install")
async def install_speech(request: Request):
    _admin(request)
    if not supported() and TTS_ENGINE is None:
        raise HTTPException(409, "Natural voices need a Mac with Apple Silicon")
    if TTS_JOB["state"] == "running":
        return status()
    langs = settings()["languages"]
    audit_log.record("voice.speech_install", {"languages": langs})
    asyncio.get_running_loop().run_in_executor(None, _tts_install_sync, langs)
    await asyncio.sleep(0.05)
    return status()


class HiggsBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    accept_license: bool


@router.post("/speech/higgs")
async def install_higgs(body: HiggsBody, request: Request):
    """Optional Higgs TTS 3 voice: the user accepts Boson AI's non-commercial licence."""
    _admin(request)
    if not body.accept_license:
        raise HTTPException(422, "Higgs TTS 3 can only be used after accepting its licence")
    if not supported() and TTS_ENGINE is None:
        raise HTTPException(409, "Natural voices need a Mac with Apple Silicon")
    if not tts_installed():
        raise HTTPException(409, "Install the natural voices first")
    if TTS_JOB["state"] == "running":
        return status()
    save_settings({"higgs_license": time.strftime("%Y-%m-%dT%H:%M:%S%z")})
    audit_log.record("voice.higgs_install", {"license": HIGGS_INFO["license"]})
    asyncio.get_running_loop().run_in_executor(None, _higgs_install_sync)
    await asyncio.sleep(0.05)
    return status()


@router.post("/speech/matcha")
async def install_matcha(request: Request):
    """Optional Matcha-TTS PL voice (CC BY-SA 4.0): the fastest Polish voice."""
    _admin(request)
    if not supported() and TTS_ENGINE is None:
        raise HTTPException(409, "Natural voices need a Mac with Apple Silicon")
    if not tts_installed():
        raise HTTPException(409, "Install the natural voices first")
    if TTS_JOB["state"] == "running":
        return status()
    audit_log.record("voice.matcha_install", {"license": MATCHA_INFO["license"]})
    asyncio.get_running_loop().run_in_executor(None, _matcha_install_sync)
    await asyncio.sleep(0.05)
    return status()


def _lang(lang):
    code = lang_code_of(lang)
    if code not in NATURAL:
        raise HTTPException(404, "No natural voice for this language")
    return code


def refs_view(code):
    s = settings()
    voices = say_voices(SAY_LOCALE[code]) if code in SAY_LOCALE and sys.platform == "darwin" else []
    own = own_ref(code, s)
    meta = (s.get("own_refs") or {}).get(code) or {}
    return {"language": code, "choice": ref_choice(code, s), "engine": engine_for(code, s),
            "copies_voice": engine_for(code, s) in ("omnivoice", "higgs"),
            "voices": [{"id": "say:" + v["name"], **v} for v in voices],
            "synthetic": synth_voices(code),
            "own": {"seconds": meta.get("seconds"), "text": meta.get("text"), "at": meta.get("at")} if own else None,
            "read_text": REF_TEXT.get(code),
            "whisper": installed() and (ENGINE is not None or model_downloaded(s["model"]))}


@router.get("/speech/refs/{lang}")
async def get_refs(lang: str):
    """Which voice OmniVoice and Higgs copy for this language."""
    return await asyncio.to_thread(refs_view, _lang(lang))


class RefChoice(BaseModel):
    model_config = ConfigDict(extra="forbid")
    choice: str = Field(max_length=120)


@router.put("/speech/refs/{lang}")
async def put_ref(lang: str, body: RefChoice, request: Request):
    _admin(request)
    code = _lang(lang)
    if body.choice == "own" and not own_ref(code):
        raise HTTPException(409, "Record or upload your own sample first")
    if body.choice.startswith("synth:"):
        if body.choice not in {v["id"] for v in synth_voices(code)}:
            raise HTTPException(422, "This voice is not installed")
        if not _ref_ok(synth_path(code, body.choice[6:])):
            await make_synth_ref(code, body.choice[6:])
    elif body.choice.startswith("say:"):
        names = {v["name"] for v in await asyncio.to_thread(say_voices, SAY_LOCALE.get(code, ""))}
        if body.choice[4:] not in names:
            raise HTTPException(422, "This macOS voice is not installed")
    elif body.choice not in ("auto", "own"):
        raise HTTPException(422, "Unknown voice")
    choices = dict(settings().get("ref_voices") or {})
    choices[code] = body.choice
    save_settings({"ref_voices": choices})
    _BAD_REF.pop(code, None)
    return await asyncio.to_thread(refs_view, code)


@router.post("/speech/refs/{lang}/own")
async def post_own_ref(lang: str, request: Request):
    """The user's own sample: a recording made in the app or an uploaded audio file.
    ?text= gives the words (when the sentence shown was read aloud); otherwise Whisper
    writes them down if voice input is installed."""
    _admin(request)
    code = _lang(lang)
    data = bytearray()
    async for chunk in request.stream():
        data += chunk
        if len(data) > OWN_MAX_BYTES:
            raise HTTPException(413, "The file is too large (12 MB at most)")
    if not data:
        raise HTTPException(422, "Empty recording")
    text = (request.query_params.get("text") or "").strip()[:600] or None
    if not text and installed() and data[:4] == b"RIFF":
        try:
            text = (await transcribe(bytes(data), code)).get("text") or None
        except HTTPException:
            text = None
    meta = await asyncio.to_thread(save_own_ref, code, bytes(data), text)
    if not meta.get("text") and installed():
        try:                                   # an uploaded M4A/MP3: write the words down from the converted WAV
            wav = (REF_DIR / meta["file"]).read_bytes()
            heard = (await transcribe(wav, code)).get("text") or None
            if heard:
                refs = dict(settings().get("own_refs") or {})
                refs[code] = {**refs[code], "text": heard[:600]}
                save_settings({"own_refs": refs})
        except (HTTPException, OSError):
            pass
    audit_log.record("voice.own_sample", {"language": code, "seconds": meta.get("seconds")})
    return await asyncio.to_thread(refs_view, code)


@router.delete("/speech/refs/{lang}/own")
async def delete_own_ref(lang: str, request: Request):
    """Removes the user's own sample (on their click) and goes back to the macOS voice."""
    _admin(request)
    code = _lang(lang)
    own = own_ref(code)
    if own:
        own["path"].unlink(missing_ok=True)
    refs = dict(settings().get("own_refs") or {})
    refs.pop(code, None)
    choices = dict(settings().get("ref_voices") or {})
    if choices.get(code) == "own":
        choices[code] = "auto"
    save_settings({"own_refs": refs, "ref_voices": choices})
    return await asyncio.to_thread(refs_view, code)


class SpeakBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    engine: str | None = Field(default=None, pattern=r"^(kokoro|omnivoice|higgs|matcha)$")
    text: str = Field(min_length=1, max_length=4000)
    lang: str = Field(default="en", max_length=10)
    voice: str | None = Field(default=None, max_length=20)
    speed: float | None = Field(default=None, ge=0.7, le=1.4)


@router.post("/speak")
async def post_speak(body: SpeakBody):
    wav, ms = await speak(body.text, body.lang, body.voice, body.speed, body.engine)
    return Response(content=wav, media_type="audio/wav",
                    headers={"X-Voice-Ms": str(ms), "Cache-Control": "no-store"})


class WarmBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    languages: list[str] = Field(default_factory=list, max_length=12)


@router.post("/warm")
async def post_warm(body: WarmBody):
    """Starts loading Whisper and the voices in the background; returns at once."""
    task = asyncio.create_task(warm([lang_code_of(x) for x in body.languages]))
    _BACKGROUND.add(task)
    task.add_done_callback(_BACKGROUND.discard)
    return {"warming": True, "speech": natural_status()["active"]}


_BACKGROUND = set()
