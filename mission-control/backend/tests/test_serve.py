"""app.serve: a start that fails must end with an error, so launchd starts the service again."""
import asyncio
import os
import subprocess
import sys
from pathlib import Path

import pytest

from app import serve
from app.services import lan, lifecycle

BACKEND = Path(__file__).resolve().parents[1]


def outcome(monkeypatch, fake_serve):
    from app.monitoring import backups
    from app.system import database
    monkeypatch.setattr(backups, "apply_pending_restore", lambda: None)
    monkeypatch.setattr(database, "on_startup", lambda: None)
    monkeypatch.setattr(serve.MainServer, "serve", fake_serve)
    monkeypatch.setattr(serve.MainServer, "presses", 0)

    async def nothing(self):
        pass
    monkeypatch.setattr(serve.LanController, "apply", nothing)
    monkeypatch.setattr(serve.LanController, "stop", nothing)
    for where, name in ((lan, "APPLY"), (lifecycle, "RESTART"), (lifecycle, "STOP")):
        monkeypatch.setattr(where, name, None)
    return asyncio.run(serve.main())


def test_broken_code_is_a_failed_start(monkeypatch, capsys):
    async def broken(self):
        raise NameError("PAGE_RULES")
    assert outcome(monkeypatch, broken) == "failed"
    assert "PAGE_RULES" in capsys.readouterr().err


def test_port_in_use_or_failed_startup_is_a_failed_start(monkeypatch):
    async def gives_up(self):
        self.should_exit = True
    assert outcome(monkeypatch, gives_up) == "failed"


def test_clean_stop_and_restart(monkeypatch):
    async def stops(self):
        self.started = True
        await asyncio.sleep(0.06)
        lifecycle.STOP()
    assert outcome(monkeypatch, stops) == "stopped"

    async def restarts(self):
        self.started = True
        await asyncio.sleep(0.06)
        lifecycle.RESTART()
    assert outcome(monkeypatch, restarts) == "restart"


def test_ctrl_c_while_starting_is_a_stop(monkeypatch):
    async def cancelled(self):
        serve.MainServer.presses = 1
        raise asyncio.CancelledError
    assert outcome(monkeypatch, cancelled) == "stopped"


@pytest.mark.parametrize("problem", ["raise NameError('half an edit')", "raise SyntaxError('half an edit')"])
def test_process_ends_with_an_error_code(tmp_path, problem):
    """The real program with an app.main that cannot be imported: nothing listens, exit code 1."""
    code = f"""
import runpy, sys
class Broken:
    def find_spec(self, name, path=None, target=None):
        if name == "app.main":
            {problem}
sys.meta_path.insert(0, Broken())
runpy.run_module("app.serve", run_name="__main__")
"""
    for d in ("d", "c", "h"):
        (tmp_path / d).mkdir(mode=0o700)
    env = {**os.environ, "LOCAL_AI_DATA_DIR": str(tmp_path / "d"), "LOCAL_AI_CONFIG_DIR": str(tmp_path / "c"),
           "LOCAL_AI_HELPER_DIR": str(tmp_path / "h"), "LOCAL_AI_PORT": "18097", "LOCAL_AI_SERVICE": "0"}
    r = subprocess.run([sys.executable, "-c", code], cwd=BACKEND, env=env, capture_output=True, text=True, timeout=60)
    assert r.returncode == 1, r.stderr
    assert "half an edit" in r.stderr and "Backend did not start." in r.stdout
