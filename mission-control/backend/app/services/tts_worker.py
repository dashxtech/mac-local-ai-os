"""Natural voices worker (mlx-audio), run by the app with its own Python.

It lives in a separate virtual environment (data/tts-venv) so the speech
models and their libraries never touch the app's own packages, and it keeps
the loaded models in memory between sentences. One JSON request per line on
stdin, one JSON answer per line on stdout:

  {"op": "speak", "repo": "...", "text": "...", "lang_code": "a", "voice": "af_heart", "speed": 1.0}
    -> {"ok": true, "wav": "<base64 16-bit mono WAV>", "ms": 412, "seconds": 2.1}
  {"op": "load", "repos": ["..."]}  -> {"ok": true, "ms": ...}
  {"op": "ping"}                     -> {"ok": true}

It quits on its own after IDLE seconds without a request, which frees the
memory; the app starts it again when needed.

This file must not import anything from the app.
"""
import base64
import inspect
import io
import json
import os
import select
import sys
import time
import wave

IDLE = int(os.environ.get("LAIOS_TTS_IDLE", "600"))
KEEP_MODELS = 2  # the voices in use (e.g. English + Polish); older ones are dropped
MODELS = {}
CONDS = {}       # (repo, reference clip) -> prepared voice conditioning


def _out(obj):
    sys.stdout.write(json.dumps(obj) + "\n")
    sys.stdout.flush()


def clear_cache():
    try:
        import mlx.core as mx
        (getattr(mx, "clear_cache", None) or mx.metal.clear_cache)()
    except Exception:  # noqa: BLE001
        pass


def load(repo):
    if repo in MODELS:
        MODELS[repo] = MODELS.pop(repo)        # most recently used last
        return MODELS[repo]
    while len(MODELS) >= KEEP_MODELS:
        old = next(iter(MODELS))
        MODELS.pop(old)
        for key in [k for k in CONDS if k[0] == old]:
            CONDS.pop(key, None)
        import gc
        gc.collect()
        clear_cache()
    if "#" in repo:                     # Matcha-TTS PL: "repo#voice" (ONNX, not mlx-audio)
        MODELS[repo] = load_matcha(repo)
        return MODELS[repo]
    from mlx_audio.tts.utils import load as load_tts
    MODELS[repo] = load_tts(repo)
    return MODELS[repo]


def _espeak():
    """Matcha phonemizes with espeak-ng: use the copy bundled in espeakng-loader
    (installed for Kokoro), so nobody needs Homebrew."""
    try:
        import espeakng_loader
        lib, data = espeakng_loader.get_library_path(), espeakng_loader.get_data_path()
        os.environ.setdefault("PHONEMIZER_ESPEAK_LIBRARY", str(lib))
        os.environ.setdefault("ESPEAK_DATA_PATH", str(data))
        from phonemizer.backend.espeak.wrapper import EspeakWrapper
        EspeakWrapper.set_library(str(lib))
        if hasattr(EspeakWrapper, "set_data_path"):
            EspeakWrapper.set_data_path(str(data))
    except Exception:  # noqa: BLE001 - a system espeak-ng may still be found
        pass


def _hf_snapshot(repo, need):
    """The downloaded snapshot folder of a repo, read straight from the Hugging Face
    cache. Not snapshot_download(local_files_only=True): newer huggingface_hub calls a
    snapshot "incomplete" when files we chose not to download (PyTorch weights,
    samples) are missing."""
    from pathlib import Path
    hub = os.environ.get("HF_HUB_CACHE") or os.path.join(
        os.environ.get("HF_HOME") or os.path.expanduser("~/.cache/huggingface"), "hub")
    d = Path(hub) / ("models--" + repo.replace("/", "--"))
    try:
        main = (d / "refs" / "main").read_text().strip()
    except OSError:
        main = ""
    snaps = [d / "snapshots" / main] if main else []
    try:
        snaps += sorted((d / "snapshots").iterdir(), key=lambda p: p.stat().st_mtime, reverse=True)
    except OSError:
        pass
    for snap in snaps:
        if (snap / need).exists():
            return str(snap)
    raise RuntimeError(f"{repo} is not downloaded (no {need}); download it again in Settings > Add-ons")


def _matcha_code(root):
    """A real copy of Matcha's Python files (tts.py + frontend/). In the Hugging Face
    cache they are links into blobs/, and the code finds its frontend folder with
    Path(__file__).resolve(), which lands in blobs/ where there is no frontend."""
    import shutil
    from pathlib import Path
    snap = Path(root)
    dest = snap.parent.parent / "laios-code" / snap.name
    files = ["tts.py"] + [f"frontend/{p.name}" for p in (snap / "frontend").iterdir() if p.is_file()]
    if not (snap / "frontend" / "text.py").exists():
        raise RuntimeError("the Matcha download has no frontend/text.py; download it again in Settings > Add-ons")
    for rel in files:
        out = dest / rel
        if not out.exists() or out.stat().st_size != (snap / rel).stat().st_size:
            out.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(snap / rel, out)      # follows the link: a real file
    return str(dest)


def load_matcha(repo):
    base, voice = repo.split("#", 1)
    root = _hf_snapshot(base, f"{voice}/voices.json")
    if not os.path.exists(os.path.join(root, "tts.py")):
        raise RuntimeError("the Matcha download has no tts.py; download it again in Settings > Add-ons")
    _espeak()
    code = _matcha_code(root)
    if code not in sys.path:
        sys.path.insert(0, code)
    from tts import EdgeTTS
    from pathlib import Path
    model = EdgeTTS(voice=voice, precision="int8", steps=2, root=Path(root))
    try:
        cfg = json.loads((Path(root) / voice / "voices.json").read_text())
        model._laios_scale = float(cfg.get("length_scale") or 1.0)
    except (OSError, ValueError, TypeError, AttributeError):
        model._laios_scale = 1.0
    try:
        model.warmup()
    except Exception:  # noqa: BLE001
        pass
    return model


def speak_matcha(model, req):
    speed = float(req.get("speed") or 1.0)
    kw = {"stream": False, "seed": 1}
    if abs(speed - 1.0) > 0.01:
        kw["tempo"] = getattr(model, "_laios_scale", 1.0) / speed     # length scale: lower = faster
    audio = model.synthesize(req["text"], **kw)
    return to_wav(audio, 22050)


def _kwargs(fn, kw):
    """Pass only what this model's generate() understands."""
    try:
        params = inspect.signature(fn).parameters
    except (TypeError, ValueError):
        return kw
    if any(p.kind == p.VAR_KEYWORD for p in params.values()):
        return kw
    return {k: v for k, v in kw.items() if k in params}


def to_wav(audio, rate):
    import numpy as np
    a = np.asarray(audio, dtype=np.float32).reshape(-1)
    peak = float(np.max(np.abs(a))) if a.size else 0.0
    if peak > 1.0:
        a = a / peak
    # a few ms of fade in/out avoids clicks between sentences
    n = min(len(a) // 4, int(rate * 0.008))
    if n > 0:
        ramp = np.linspace(0.0, 1.0, n, dtype=np.float32)
        a[:n] *= ramp
        a[-n:] *= ramp[::-1]
    pcm = (a * 32767.0).astype("<i2").tobytes()
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(int(rate))
        w.writeframes(pcm)
    return buf.getvalue(), len(a) / float(rate)


def read_wav(path):
    import numpy as np
    with wave.open(path) as w:
        rate, ch, frames = w.getframerate(), w.getnchannels(), w.readframes(w.getnframes())
    a = np.frombuffer(frames, dtype="<i2").astype(np.float32) / 32768.0
    if ch > 1:
        a = a.reshape(-1, ch).mean(axis=1)
    return a, rate


def speak(req):
    import numpy as np
    model = load(req["repo"])
    if "#" in req["repo"]:
        return speak_matcha(model, req)
    kw = {"text": req["text"], "speed": float(req.get("speed") or 1.0), "verbose": False}
    if req.get("voice"):
        kw["voice"] = req["voice"]
    if req.get("lang_code"):
        kw["lang_code"] = req["lang_code"]
    ref = req.get("ref")
    key = (req["repo"], ref)
    if "higgs" in req["repo"].lower():                           # Higgs TTS 3: clone the native voice
        if ref:
            if key not in CONDS:
                CONDS[key] = model.encode_reference_audio(ref)
            kw["ref_audio_codes"] = CONDS[key]
            if req.get("ref_text"):
                kw["ref_text"] = req["ref_text"]
        kw.update(temperature=0.8, max_new_tokens=2048)
        kw.pop("lang_code", None)
    elif ref and hasattr(model, "prepare_conditionals"):          # Chatterbox
        if key not in CONDS:
            import mlx.core as mx
            samples, rate = read_wav(ref)
            CONDS[key] = model.prepare_conditionals(mx.array(samples), rate, 0.5)
        kw["conds"] = CONDS[key]
    elif ref and getattr(model, "audio_tokenizer", None) is not None:   # OmniVoice: same voice every sentence
        if key not in CONDS:
            from mlx_audio.tts.models.omnivoice.utils import create_voice_clone_prompt
            CONDS[key] = create_voice_clone_prompt(ref, tokenizer=model.audio_tokenizer, max_duration_s=10.0)
        kw["ref_tokens"] = CONDS[key]
        if req.get("ref_text"):
            kw["ref_text"] = req["ref_text"]
    if "omnivoice" in req["repo"].lower():
        kw["num_steps"] = int(req.get("steps") or 16)
    if "chatterbox" in req["repo"]:
        kw.update(exaggeration=0.5, cfg_weight=0.5, temperature=0.8)
    parts = []
    rate = getattr(model, "sample_rate", 24000)
    for r in model.generate(**_kwargs(model.generate, kw)):
        parts.append(np.array(r.audio, dtype=np.float32).reshape(-1))
        rate = getattr(r, "sample_rate", rate) or rate
    if not parts:
        raise RuntimeError("the voice model returned no audio")
    return to_wav(np.concatenate(parts), rate)


def handle(req):
    op = req.get("op")
    started = time.monotonic()
    if op == "ping":
        return {"ok": True}
    if op == "load":
        for repo in req.get("repos") or []:
            load(repo)
        return {"ok": True, "ms": int((time.monotonic() - started) * 1000), "loaded": sorted(MODELS)}
    if op == "speak":
        wav, seconds = speak(req)
        clear_cache()
        sys.stderr.write(f"[laios] spoke with {req.get('repo')} in {int((time.monotonic() - started) * 1000)} ms\n")
        sys.stderr.flush()
        return {"ok": True, "wav": base64.b64encode(wav).decode(), "seconds": round(seconds, 2),
                "ms": int((time.monotonic() - started) * 1000), "loaded": sorted(MODELS)}
    return {"ok": False, "error": f"unknown op {op!r}"}


def main():
    # libraries print progress to stdout; keep stdout for answers only
    real_out = sys.stdout
    sys.stdout = sys.stderr
    global _out

    def _out(obj):  # noqa: F811
        real_out.write(json.dumps(obj) + "\n")
        real_out.flush()

    _out({"ok": True, "ready": True})
    while True:
        ready, _, _ = select.select([sys.stdin], [], [], IDLE)
        if not ready:
            return          # idle: free the memory
        line = sys.stdin.readline()
        if not line:
            return
        try:
            req = json.loads(line)
        except ValueError:
            _out({"ok": False, "error": "bad request"})
            continue
        try:
            _out(handle(req))
        except Exception as exc:  # noqa: BLE001
            import traceback
            sys.stderr.write(f"[laios] {req.get('op')} {req.get('repo') or req.get('repos')} failed:\n")
            traceback.print_exc(file=sys.stderr)
            sys.stderr.flush()
            _out({"ok": False, "error": f"{type(exc).__name__}: {exc}"[:400]})


if __name__ == "__main__":
    main()
