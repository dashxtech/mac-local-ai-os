import asyncio
import os
import time

from app.services import lifecycle
from app.system import autoreload


def _touch(path, when=None):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("x")
    if when:
        os.utime(path, (when, when))


def test_enabled_only_in_service(monkeypatch):
    monkeypatch.delenv("LOCAL_AI_SERVICE", raising=False)
    assert not autoreload.enabled()
    monkeypatch.setenv("LOCAL_AI_SERVICE", "1")
    assert autoreload.enabled()
    monkeypatch.setenv("LOCAL_AI_AUTO_RELOAD", "0")
    assert not autoreload.enabled()


def test_newest_skips_build_folders(tmp_path):
    old = time.time() - 1000
    _touch(tmp_path / "a.py", old)
    _touch(tmp_path / "__pycache__" / "b.py")
    _touch(tmp_path / "node_modules" / "c.py")
    assert autoreload._newest([tmp_path], (".py",)) == old


def test_watch_rebuilds_ui_and_restarts(tmp_path, monkeypatch):
    be, fe = tmp_path / "be", tmp_path / "fe"
    start = time.time() - 1000
    _touch(be / "x.py", start)
    _touch(fe / "src" / "App.tsx", start)
    _touch(fe / "dist" / "index.html", start + 1)
    monkeypatch.setattr(autoreload, "BACKEND", be)
    monkeypatch.setattr(autoreload, "FRONTEND", fe)
    monkeypatch.setattr(autoreload, "INTERVAL", 0.01)
    monkeypatch.setattr(autoreload, "SETTLE", 0)
    builds, restarts = [], []

    def fake_build():
        builds.append(1)
        _touch(fe / "dist" / "index.html")

    monkeypatch.setattr(autoreload, "build_frontend", fake_build)
    monkeypatch.setattr(lifecycle, "RESTART", lambda: restarts.append(1))

    async def run():
        task = asyncio.create_task(autoreload.watch())
        await asyncio.sleep(0.05)
        assert not builds and not restarts           # nothing changed yet
        _touch(fe / "src" / "App.tsx", start + 50)    # UI change
        _touch(be / "x.py", start + 50)               # backend change
        await asyncio.wait_for(task, 2)

    asyncio.run(run())
    assert builds == [1] and restarts == [1]
    assert autoreload.STATE["last_build"] and autoreload.STATE["last_reload"]


def test_failed_build_not_retried_until_new_change(tmp_path, monkeypatch):
    fe = tmp_path / "fe"
    start = time.time() - 1000
    _touch(tmp_path / "be" / "x.py", start)
    _touch(fe / "src" / "App.tsx", start)
    _touch(fe / "dist" / "index.html", start + 1)
    monkeypatch.setattr(autoreload, "BACKEND", tmp_path / "be")
    monkeypatch.setattr(autoreload, "FRONTEND", fe)
    monkeypatch.setattr(autoreload, "INTERVAL", 0.01)
    monkeypatch.setattr(autoreload, "SETTLE", 0)
    calls = []

    def broken():
        calls.append(1)
        raise RuntimeError("syntax error")

    monkeypatch.setattr(autoreload, "build_frontend", broken)
    monkeypatch.setattr(lifecycle, "RESTART", None)

    async def run():
        task = asyncio.create_task(autoreload.watch())
        await asyncio.sleep(0.03)
        _touch(fe / "src" / "App.tsx", start + 50)
        await asyncio.sleep(0.3)
        task.cancel()

    asyncio.run(run())
    assert calls == [1]
    assert "syntax error" in autoreload.STATE["last_error"]


def test_fix_script_modes(tmp_path, monkeypatch):
    scripts = tmp_path / "scripts"
    _touch(scripts / "laios")
    _touch(scripts / "run.sh")
    (scripts / "laios").chmod(0o644)
    monkeypatch.setattr(autoreload, "BASE_DIR", tmp_path)
    autoreload.fix_script_modes()
    assert os.access(scripts / "laios", os.X_OK) and os.access(scripts / "run.sh", os.X_OK)
