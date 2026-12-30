"""New versions of the local engines: check, update, idle restart, going back."""
import asyncio
import plistlib
import time

import httpx
import pytest

from tests.test_gateway_persistence import HEADERS, client, fake  # noqa: F401
from app.services import ai_gateway, engine_install as ei, engine_updates as eu, model_operations

M5 = {"chip": "Apple M5 Max", "memory_gb": 128, "apple_silicon": True, "macos": "26.4"}
FORMULA = 'class Splash < Formula\n  url "https://github.com/incoai/splash/releases/download/{v}/splash-{v}-arm64-macos26.tar.gz"\n'


def test_versions_are_compared():
    assert eu.newer("1.9.1", "1.8.0") and eu.newer("v0.40.25", "0.40.9") and eu.newer("0.0.27+1", "0.0.25-1")
    assert eu.newer("0.4.32+3", "0.4.32+1") and eu.newer("1.0.0", "1.0.0rc1")
    assert not eu.newer("1.9.1", "1.9.1_1") and not eu.newer("0.4.32+3", "0.4.32")
    assert not eu.newer("1.8.0", "1.9.1") and not eu.newer(None, "1") and not eu.newer("1.0", "1.0.0")


@pytest.fixture
def mac(tmp_path, monkeypatch):
    """A fake Mac with Homebrew, an Applications folder and a maker's site."""
    prefix, apps = tmp_path / "brew", tmp_path / "Applications"
    for d in (prefix / "bin", prefix / "opt", apps):
        d.mkdir(parents=True)
    (prefix / "bin/brew").write_text("")
    st = {"prefix": prefix, "apps": apps, "calls": [], "latest": "1.9.1", "restarts": [], "pid": 10,
          "running": True, "active": 0, "site": 200, "team": {}}

    def keg(version, engine="splash"):
        b = prefix / "Cellar" / engine / version / "bin"
        b.mkdir(parents=True)
        (b / engine).write_text(version)
        if version != "1.8.0":
            (b / "splash-new").write_text(version)

    def use(version, engine="splash"):
        linked = prefix / "var/homebrew/linked"
        linked.mkdir(parents=True, exist_ok=True)
        for link, to in ((prefix / "opt" / engine, f"../Cellar/{engine}/{version}"),
                         (prefix / "bin" / engine, f"../Cellar/{engine}/{version}/bin/{engine}"),
                         (linked / engine, f"../../../Cellar/{engine}/{version}")):
            link.unlink(missing_ok=True)
            link.symlink_to(to)
    st.update(keg=keg, use=use)

    async def run(argv, timeout=600, env=None):
        st["calls"].append(argv)
        if argv[0].endswith("/brew") and argv[1] == "upgrade":
            keg(st["latest"])
            use(st["latest"])
        if argv[0].endswith("/brew") and argv[1] == "link":      # like the real one: always the newest
            use(max(k.name for k in (prefix / "Cellar" / argv[-1]).iterdir()))
        return 0, ""

    async def state():
        return {"reachable": True, "ready": True, "pid": st["pid"], "active_requests": st["active"]}

    def control(svc, action):
        st["restarts"].append((svc["label"], action))
        st["pid"] += 1

    def handler(request):
        if request.url.host == "raw.githubusercontent.com":
            return httpx.Response(st["site"], text=FORMULA.format(v=st["latest"]))
        if request.url.host == "api.github.com":
            return httpx.Response(st["site"], json={"tag_name": "v" + st["latest"]})
        raise httpx.ConnectError("refused")

    from app.monitoring import services
    monkeypatch.setattr(ei, "run", run)
    monkeypatch.setattr(ei, "TRANSPORT", httpx.MockTransport(handler))
    monkeypatch.setattr(ei, "app_dirs", lambda: [apps])
    monkeypatch.setattr(ei, "lms_path", lambda: None)
    monkeypatch.setattr(ei, "machine", lambda: dict(M5))
    monkeypatch.setattr(ei, "TMP_DIR", str(tmp_path))
    monkeypatch.setattr(eu, "BREW_DIRS", [prefix])
    monkeypatch.setattr(eu, "POLL", 0.01)
    monkeypatch.setattr(eu, "splash_state", state)
    monkeypatch.setattr(eu, "processes", lambda e, fresh=False: [(None, "brew")] if st["running"] and e == "splash" else [])
    monkeypatch.setattr(eu, "_started", lambda p: time.time() + 5)
    monkeypatch.setattr(eu, "launchd_service", lambda e: {"label": "com.local.splash"})
    monkeypatch.setattr(services, "control", control)
    ei.JOBS.clear()
    yield st
    ei.JOBS.clear()


async def _finish(engine="splash"):
    for _ in range(500):
        if ei.JOBS[engine]["state"] != "running":
            return ei.JOBS[engine]
        await asyncio.sleep(0.01)
    raise AssertionError("job did not finish")


def _update(engine="splash"):
    ei.start(engine, "update", lambda job: eu._update(engine, job))


def test_check_shows_the_newer_version_and_keeps_it_when_the_site_is_down(mac):
    mac["keg"]("1.8.0")
    mac["use"]("1.8.0")
    v = asyncio.run(eu.check("splash"))
    assert (v["kind"], v["installed"], v["latest"], v["available"]) == ("brew", "1.8.0", "1.9.1", True)
    mac["site"] = 500
    v = asyncio.run(eu.check("splash"))
    assert v["latest"] == "1.9.1" and v["available"] and "500" in v["error"]
    assert eu.view("ollama") is None


def test_homebrew_update_waits_for_the_answer_then_restarts(mac):
    mac["keg"]("1.8.0")
    mac["use"]("1.8.0")
    mac["active"] = 1

    async def go():
        _update()
        for _ in range(100):
            await asyncio.sleep(0.01)
            if "Waiting" in ei.JOBS["splash"]["step"]:
                break
        assert "Waiting" in ei.JOBS["splash"]["step"]
        assert not mac["restarts"] and eu.brew_info("splash")["version"] == "1.8.0"
        assert eu.running()
        mac["active"] = 0
        return await _finish()
    job = asyncio.run(go())
    assert job["state"] == "done", job
    assert mac["restarts"] == [("com.local.splash", "restart")]
    v = eu.view("splash")
    assert v["installed"] == "1.9.1" and not v["available"] and v["previous"] == "1.8.0"
    assert not model_operations.operation_lock.locked()


def test_an_answer_that_never_ends_stops_the_update_not_the_engine(mac, monkeypatch):
    mac["keg"]("1.8.0")
    mac["use"]("1.8.0")
    monkeypatch.setattr(eu, "WAIT_IDLE", 0.05)
    monkeypatch.setattr(ai_gateway, "open_answers", 1)

    async def go():
        _update()
        return await _finish()
    job = asyncio.run(go())
    assert job["state"] == "failed" and "not restarted" in job["error"]
    assert not mac["restarts"] and eu.view("splash")["installed"] == "1.8.0"


def test_go_back_and_forward_without_a_download(mac):
    mac["keg"]("1.8.0")
    mac["keg"]("1.9.1")
    mac["use"]("1.9.1")

    async def go():
        ei.start("splash", "previous", lambda job: eu._previous("splash", "1.8.0", job))
        assert (await _finish())["state"] == "done"
        v = eu.view("splash")
        assert v["installed"] == "1.8.0"
        assert (mac["prefix"] / "bin/splash").read_text() == "1.8.0"
        assert (mac["prefix"] / "opt/splash/bin/splash").read_text() == "1.8.0"
        assert (mac["prefix"] / "var/homebrew/linked/splash").resolve().name == "1.8.0"
        _update()
        return await _finish()
    assert asyncio.run(go())["state"] == "done"
    assert eu.view("splash")["installed"] == "1.9.1" and len(mac["restarts"]) == 2
    assert not any(c[1] in ("upgrade", "fetch") for c in mac["calls"])
    assert (mac["prefix"] / "bin/splash").read_text() == "1.9.1" and (mac["prefix"] / "bin/splash-new").exists()


def test_a_switch_that_did_not_happen_is_not_reported_as_done(mac, monkeypatch):
    mac["keg"]("1.8.0")
    mac["keg"]("1.9.1")
    mac["use"]("1.9.1")
    monkeypatch.setattr(eu, "switch_links", lambda *a: None)

    async def go():
        ei.start("splash", "previous", lambda job: eu._previous("splash", "1.8.0", job))
        return await _finish()
    job = asyncio.run(go())
    assert job["state"] == "failed" and "1.9.1 is in use" in job["error"] and not mac["restarts"]


def test_missing_service_rights_are_explained_and_the_lock_is_released(mac, monkeypatch):
    from app.monitoring import services
    mac["keg"]("1.8.0")
    mac["use"]("1.8.0")

    def no(svc, action):
        raise PermissionError("Run once in Terminal: install-service-control.sh")
    monkeypatch.setattr(services, "control", no)

    async def go():
        _update()
        return await _finish()
    job = asyncio.run(go())
    assert job["state"] == "failed" and "install-service-control" in job["error"]
    assert not model_operations.operation_lock.locked()


def _app(folder, name, version):
    c = folder / name / "Contents"
    c.mkdir(parents=True)
    (c / "Info.plist").write_bytes(plistlib.dumps({"CFBundleShortVersionString": version}))
    return folder / name


@pytest.fixture
def app_mac(mac, monkeypatch):
    import shutil
    mac.update(latest="0.40.25", open_code=0)
    _app(mac["apps"], "Ollama.app", "0.40.1")

    async def fetch(engine_id, job, folder, urls=None, app_name=None):
        return _app(folder, "Ollama.app", "0.40.25")

    async def run(argv, timeout=600, env=None):
        tool = argv[0].rsplit("/", 1)[-1]
        mac["calls"].append(argv)
        if tool == "ditto":
            shutil.copytree(argv[1], argv[2])
        if tool == "codesign":
            return 0, "TeamIdentifier=" + mac["team"].get("laios-engine-" in argv[-1], "ABC")
        if tool == "open" and eu.app_version(argv[-1]) == "0.40.25":
            return mac["open_code"], ""
        return 0, ""

    async def quit_app(app, engine_id):
        return True

    async def yes(*a, **k):
        return True

    async def idle(engine_id):
        return None
    monkeypatch.setattr(ei, "fetch_app", fetch)
    monkeypatch.setattr(ei, "run", run)
    monkeypatch.setattr(ei, "port_open", yes)
    monkeypatch.setattr(eu, "quit_app", quit_app)
    monkeypatch.setattr(eu, "busy", idle)
    return mac


@pytest.mark.parametrize("case,version", [("ok", "0.40.25"), ("does not start", "0.40.1"), ("other maker", "0.40.1")])
def test_app_update_puts_the_old_app_back_when_something_is_wrong(app_mac, case, version):
    if case == "does not start":
        app_mac["open_code"] = 1
    if case == "other maker":
        app_mac["team"][True] = "XYZ"

    async def go():
        _update("ollama")
        return await _finish("ollama")
    job = asyncio.run(go())
    assert job["state"] == ("done" if case == "ok" else "failed"), job
    assert eu.view("ollama")["installed"] == version
    assert [p.name for p in app_mac["apps"].iterdir()] == ["Ollama.app"]


def test_new_version_is_announced_once(mac, monkeypatch):
    from app.workflows import notify
    from app.agents import vm
    from app.services import addon_updates
    monkeypatch.setattr(vm, "cli", lambda: None)   # add-ons of the Mac the tests run on do not count
    monkeypatch.setattr(addon_updates, "voice_engine_version", lambda: None)
    told = []
    monkeypatch.setattr(notify, "notify", lambda title, *a, **k: told.append(title))
    mac["keg"]("1.8.0")
    mac["use"]("1.8.0")
    asyncio.run(eu.check_due())
    eu.save("splash", tried_at=0)
    asyncio.run(eu.check_due())
    assert told == ["Splash 1.9.1 is available"]


def test_api(client, mac, monkeypatch):  # noqa: F811
    from app.system import setup

    async def nothing():
        return []
    monkeypatch.setattr(setup, "detect", nothing)
    client.app.include_router(eu.router)
    client.app.include_router(ei.router)
    mac["keg"]("1.8.0")
    mac["use"]("1.8.0")
    data = client.post("/api/v1/engine-install/check-updates", headers=HEADERS).json()
    by = {e["id"]: e for e in data["engines"]}
    assert by["splash"]["version"]["available"] and by["ollama"]["version"] is None
    assert client.post("/api/v1/engine-install/ollama/update", headers=HEADERS).status_code == 409
    assert client.post("/api/v1/engine-install/nope/update", headers=HEADERS).status_code == 404
    assert client.post("/api/v1/engine-install/splash/previous", headers=HEADERS, json={"version": "../x"}).status_code == 422
    assert client.post("/api/v1/engine-install/splash/previous", headers=HEADERS, json={"version": "1.0.0"}).status_code == 404


# ---- programs installed with uv ------------------------------------------------------------

@pytest.fixture
def uv(mac, tmp_path, monkeypatch):
    import sqlite3
    from app.services import uv_tools, voice
    root = tmp_path / "uv-tools"

    def put(name, version, spec=""):
        for old in (root / name).glob("lib/python3.12/site-packages/*.dist-info"):
            old.rmdir()
        (root / name / f"lib/python3.12/site-packages/{name.replace('-', '_')}-{version}.dist-info").mkdir(parents=True)
        (root / name / "uv-receipt.toml").write_text(
            f'[tool]\nrequirements = [{{ name = "{name}"{spec} }}]\n')
    put("open-webui", "0.9.0")
    put("huggingface-hub", "2.8.0", ', specifier = "==2.8.0"')
    data = tmp_path / "webui"
    data.mkdir()
    db = sqlite3.connect(data / "webui.db")
    db.execute("create table chat (id)")
    db.execute("insert into chat values (7)")
    db.commit()
    db.close()

    class Proc:
        def environ(self):
            return {"DATA_DIR": str(data)}

    async def run(argv, timeout=600, env=None):
        mac["calls"].append(argv)
        put("open-webui", "0.14.3")
        return 0, ""
    monkeypatch.setattr(ei, "run", run)
    monkeypatch.setattr(ei, "TRANSPORT", httpx.MockTransport(
        lambda r: httpx.Response(200, json={"info": {"version": "0.14.3" if "webui" in r.url.path else "2.9.0"}})))
    monkeypatch.setattr(voice, "_uv", lambda: "/bin/uv")
    monkeypatch.setattr(uv_tools, "running", lambda name: [Proc()])
    monkeypatch.setattr(uv_tools, "service", lambda name: {"id": "openwebui", "label": "com.local.openwebui"})
    return {"data": data, "tools": uv_tools}


def test_uv_program_is_updated_after_its_database_was_copied(uv, mac):
    import sqlite3
    ut = uv["tools"]
    assert [t["name"] for t in ut.tools()] == ["huggingface-hub", "open-webui"]

    async def go():
        ei.start("uv:open-webui", "update", lambda job: ut._update("open-webui", job))
        return await _finish("uv:open-webui")
    job = asyncio.run(go())
    assert job["state"] == "done", job
    assert mac["calls"] == [["/bin/uv", "tool", "upgrade", "open-webui"]]
    assert mac["restarts"] == [("com.local.openwebui", "restart")]
    copy = uv["data"] / "webui.db.before-update-from-0.9.0"
    assert sqlite3.connect(copy).execute("select id from chat").fetchall() == [(7,)]
    assert not ut.view(ut.tool("open-webui"))["available"]


def test_open_webui_is_not_updated_without_a_copy(uv, mac):
    (uv["data"] / "webui.db").unlink()

    async def go():
        ei.start("uv:open-webui", "update", lambda job: uv["tools"]._update("open-webui", job))
        return await _finish("uv:open-webui")
    job = asyncio.run(go())
    assert job["state"] == "failed" and not mac["calls"] and not mac["restarts"]


def test_uv_api_refuses_unknown_and_pinned_programs(uv, client):  # noqa: F811
    client.app.include_router(uv["tools"].router)
    assert client.post("/api/v1/uv-tools/nope/update", headers=HEADERS).status_code == 404
    r = client.post("/api/v1/uv-tools/huggingface-hub/update", headers=HEADERS)
    assert r.status_code == 409 and "2.8.0" in r.json()["detail"]


def test_own_app_wins_over_homebrew_of_another_account(monkeypatch, tmp_path):
    brew = {"version": "1.8.0", "path": "/opt/homebrew/Cellar/splash/1.8.0", "linked_at": 0, "others": ["1.7.0"]}
    monkeypatch.setattr(eu, "brew_info", lambda e: dict(brew))
    monkeypatch.setattr(eu, "brew_prefix", lambda: tmp_path)
    monkeypatch.setattr(eu, "app_version", lambda a: "1.9.3")
    monkeypatch.setattr(eu, "processes", lambda e, fresh=False: [])
    monkeypatch.setattr(eu, "find_app", lambda e: tmp_path / "Splash.app")
    monkeypatch.setattr(eu.ei, "usable", lambda p: False)
    assert eu.install_kind("splash")[0] == "app" and eu.view("splash")["installed"] == "1.9.3"
    monkeypatch.setattr(eu.ei, "usable", lambda p: True)
    real = eu.os.access
    monkeypatch.setattr(eu.os, "access", lambda p, m: False if str(p).endswith("Cellar") else real(p, m))
    assert eu.install_kind("splash")[0] == "app"        # readable, but not ours to update
    monkeypatch.setattr(eu, "find_app", lambda e: None)
    assert eu.install_kind("splash")[0] == "brew"       # the only copy this account has
    monkeypatch.setattr(eu.ei, "usable", lambda p: False)
    assert eu.install_kind("splash") == (None, None)


def test_the_background_loop_really_checks(monkeypatch):
    done, naps = [], []

    async def check_due():
        done.append(1)

    async def sleep(seconds):
        naps.append(seconds)
        if len(naps) > 1:                 # one round is enough
            raise asyncio.CancelledError
    monkeypatch.setattr(eu, "check_due", check_due)
    monkeypatch.setattr(eu.asyncio, "sleep", sleep)
    with pytest.raises(asyncio.CancelledError):
        asyncio.run(eu.loop())
    assert done == [1]
