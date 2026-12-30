"""Installing a local AI engine from the app, and its starter model."""
import asyncio
import io
import zipfile

import httpx
import pytest

from tests.test_gateway_persistence import HEADERS, client, fake  # noqa: F401
from app.services import engine_install as ei

M5 = {"chip": "Apple M5 Max", "memory_gb": 128, "apple_silicon": True, "macos": "26.4"}


def test_supported_checks_chip_and_macos():
    assert ei.supported("ollama", {**M5, "apple_silicon": False, "chip": "Intel"}) == (True, None)
    assert ei.supported("omlx", {**M5, "apple_silicon": False, "chip": "Intel"})[0] is False
    assert ei.supported("splash", M5) == (True, None)
    ok, why = ei.supported("splash", {**M5, "chip": "Apple M1 Pro"})
    assert not ok and "M3" in why
    ok, why = ei.supported("splash", {**M5, "macos": "15.6"})
    assert not ok and "26.4" in why
    assert ei.supported("omlx", {**M5, "macos": "15.0"}) == (True, None)


def test_recommended_model_per_engine_and_memory(tmp_path, monkeypatch):
    monkeypatch.setattr(ei, "DATA_DIR", tmp_path)
    assert ei.recommend("ollama", 128)["model"] == "qwen4:35b-a3b"
    assert ei.recommend("lmstudio", 16)["model"] == "qwen/qwen3.5-9b"
    assert ei.recommend("omlx", 8)["model"].startswith("mlx-community/")
    assert ei.recommend("splash", 8) is None and ei.recommend("splash", 128)["model"].endswith("8bit") and ei.recommend("ollama", 36)["uncensored"]["model"].startswith("huihui_ai/Qwen4") and "UD-Q4_K_M" in ei.recommend("splash", 36)["model"]
    (tmp_path / "model-catalog.json").write_text('{"omlx": [{"min_gb": 0, "model": "mlx-community/X-4bit"}]}')
    assert ei.recommend("omlx", 64)["model"] == "mlx-community/X-4bit"
    assert ei.recommend("ollama", 8)["model"] == "qwen3.5:4b"       # not overridden: built-in list
    (tmp_path / "model-catalog.json").write_text('[{"min_gb": 0, "model": "llama3.2:3b"}]')
    assert ei.recommend("ollama", 64)["model"] == "llama3.2:3b"   # the old list format still works


def _zip_with_app(name):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr(f"{name}/Contents/Info.plist", "x" * 2000)
    return buf.getvalue()


@pytest.fixture
def mac(tmp_path, monkeypatch):
    """A fake Mac: downloads from a mock server, macOS tools replaced by Python."""
    apps = tmp_path / "Applications"
    apps.mkdir()
    monkeypatch.setattr(ei, "TMP_DIR", str(tmp_path))
    monkeypatch.setattr(ei, "machine", lambda: dict(M5))
    monkeypatch.setattr(ei, "target_dir", lambda: apps)
    monkeypatch.setattr(ei, "app_dirs", lambda: [apps])
    calls = []
    gatekeeper = {"ok": True}

    async def run(argv, timeout=600, env=None):
        import shutil
        import zipfile as zf
        from pathlib import Path
        calls.append(argv)
        tool = argv[0].rsplit("/", 1)[-1]
        if tool == "ditto" and argv[1] == "-x":
            zf.ZipFile(argv[3]).extractall(argv[4])
        elif tool == "ditto":
            shutil.copytree(argv[1], argv[2])
        elif tool == "spctl":
            return (0, f"{argv[-1]}: accepted\nsource=Notarized Developer ID") if gatekeeper["ok"] \
                else (3, "rejected")
        elif tool == "codesign":
            return 0, ""
        elif tool == "open":
            Path(argv[-1]).exists()
        return 0, ""

    def handler(request):
        if request.url.host == "ollama.com" and request.url.path.endswith(".dmg"):
            return httpx.Response(404)
        if request.url.host == "ollama.com":
            return httpx.Response(200, content=_zip_with_app("Ollama.app"))
        if request.url.host == "127.0.0.1" and request.url.port == 11434:
            return httpx.Response(200, json={"data": []})
        raise httpx.ConnectError("refused")

    monkeypatch.setattr(ei, "run", run)
    monkeypatch.setattr(ei, "TRANSPORT", httpx.MockTransport(handler))
    ei.JOBS.clear()
    return {"apps": apps, "calls": calls, "gatekeeper": gatekeeper}


async def _wait(engine):
    for _ in range(200):
        if ei.JOBS[engine]["state"] != "running":
            return ei.JOBS[engine]
        await asyncio.sleep(0.01)
    raise AssertionError("job did not finish")


def test_installs_ollama_after_checking_the_signature(mac):
    async def go():
        ei.install("ollama")
        return await _wait("ollama")
    job = asyncio.run(go())
    assert job["state"] == "done", job
    assert (mac["apps"] / "Ollama.app/Contents/Info.plist").is_file()
    tools = [c[0].rsplit("/", 1)[-1] for c in mac["calls"]]
    assert tools.index("codesign") < tools.index("spctl") < tools.index("open")
    assert ei.app_path("ollama") == mac["apps"] / "Ollama.app"


def test_refuses_an_app_gatekeeper_rejects(mac):
    mac["gatekeeper"]["ok"] = False

    async def go():
        ei.install("ollama")
        return await _wait("ollama")
    job = asyncio.run(go())
    assert job["state"] == "failed" and "Gatekeeper" in job["error"]
    assert not (mac["apps"] / "Ollama.app").exists()


def test_second_install_while_busy_is_refused(mac):
    async def go():
        ei.install("ollama")
        with pytest.raises(Exception) as exc:
            ei.install("ollama")
        await _wait("ollama")
        return exc.value
    err = asyncio.run(go())
    assert getattr(err, "status_code", None) == 409


def test_splash_has_no_model_download(mac):
    with pytest.raises(Exception) as exc:
        ei.download_model("splash", "x/y")
    assert exc.value.status_code == 409


def test_omlx_admin_key_needed_is_explained(mac, monkeypatch):
    monkeypatch.setattr(ei, "TRANSPORT", httpx.MockTransport(lambda r: httpx.Response(401, json={"detail": "no"})))

    async def go():
        ei.download_model("omlx", "mlx-community/Qwen3-4B-4bit")
        return await _wait("omlx")
    job = asyncio.run(go())
    assert job["state"] == "failed" and "dashboard" in job["error"]


def test_api_lists_engines_and_rejects_unsupported(client, mac, monkeypatch):  # noqa: F811
    client.app.include_router(ei.router)

    async def nothing():
        return []
    from app.system import setup
    monkeypatch.setattr(setup, "detect", nothing)
    monkeypatch.setattr(ei, "machine", lambda: {**M5, "chip": "Apple M1", "macos": "15.5"})
    data = client.get("/api/v1/engine-install", headers=HEADERS).json()
    by = {e["id"]: e for e in data["engines"]}
    assert list(by) == ["ollama", "omlx", "splash", "lmstudio"]
    assert by["splash"]["supported"] is False and by["splash"]["model_download"] is False
    assert by["ollama"]["recommended"]["model"] == "qwen4:35b-a3b"
    r = client.post("/api/v1/engine-install/splash", headers=HEADERS)
    assert r.status_code == 409
    assert client.post("/api/v1/engine-install/nope", headers=HEADERS).status_code == 404
    r = client.post("/api/v1/engine-install/ollama/model", headers=HEADERS, json={"model": "bad name;rm"})
    assert r.status_code == 422


def test_lms_progress_is_read_from_its_output():
    assert ei.PCT.findall("Downloading  [=====>   ] 42.5% 1.2 GB")[-1] == "42.5"


def _splash(mac, monkeypatch, tmp_path):
    import plistlib
    from app.services import engine_autostart as auto
    app = mac["apps"] / "Splash.app"
    (app / "Contents").mkdir(parents=True)
    with open(app / "Contents/Info.plist", "wb") as f:
        plistlib.dump({"CFBundleIdentifier": "org.example.splash"}, f)
    monkeypatch.setattr(auto, "FILE", tmp_path / "engine-autostart.json")
    monkeypatch.setattr(auto, "DELAY", 0)
    monkeypatch.delenv(auto.RESTARTED, raising=False)
    return auto, app


def test_engine_starts_with_the_app_and_splash_brings_its_model(mac, monkeypatch, tmp_path):
    auto, app = _splash(mac, monkeypatch, tmp_path)
    assert auto.enabled("splash") is False and auto.enabled("omlx") is None
    assert asyncio.run(auto.start_all()) == []                      # off by default
    asyncio.run(auto.save("splash", True))
    assert mac["calls"][-1] == ["/usr/bin/defaults", "write", "org.example.splash", "startsLastModel", "-bool", "true"]
    assert auto.enabled("splash") is True
    assert asyncio.run(auto.start_all()) == ["splash"]
    assert mac["calls"][-1] == ["/usr/bin/open", "-g", str(app)]
    monkeypatch.setenv(auto.RESTARTED, "1")                         # an update does not reopen an engine you quit
    assert asyncio.run(auto.start_all()) == []
    monkeypatch.delenv(auto.RESTARTED)

    async def answers(port, seconds):
        return True
    monkeypatch.setattr(ei, "port_open", answers)                   # already running
    assert asyncio.run(auto.start_all()) == []
    asyncio.run(auto.save("splash", False))
    assert auto.enabled("splash") is False


def test_autostart_switch_over_the_api(client, mac, monkeypatch, tmp_path):  # noqa: F811
    _splash(mac, monkeypatch, tmp_path)
    client.app.include_router(ei.router)
    r = client.post("/api/v1/engine-install/splash/autostart", headers=HEADERS, json={"on": True})
    assert r.status_code == 200 and r.json() == {"autostart": True}
    listed = {e["id"]: e for e in client.get("/api/v1/engine-install", headers=HEADERS).json()["engines"]}
    assert listed["splash"]["autostart"] is True and listed["omlx"]["autostart"] is None
    assert client.post("/api/v1/engine-install/omlx/autostart", headers=HEADERS, json={"on": True}).status_code == 409


def test_installing_an_engine_turns_its_start_on_unless_you_chose(mac, monkeypatch, tmp_path):
    from app.services import engine_autostart as auto
    monkeypatch.setattr(auto, "FILE", tmp_path / "engine-autostart.json")

    async def install():
        ei.install("ollama")
        return await _wait("ollama")
    assert asyncio.run(install())["state"] == "done" and auto.load() == {"ollama": True}
    asyncio.run(auto.save("ollama", False))
    ei.JOBS.clear()
    asyncio.run(install())
    assert auto.load() == {"ollama": False}
