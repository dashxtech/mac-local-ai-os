"""A new install must start: the data folder may exist with the default mode."""
import os
import stat

import pytest

from app.services import conversation_store as store


def _use(monkeypatch, folder):
    monkeypatch.setattr(store, "DATA_DIR", folder)
    monkeypatch.setattr(store, "DB_PATH", folder / "conversations.sqlite3")


def test_data_folder_with_default_mode_is_made_private(monkeypatch, tmp_path):
    folder = tmp_path / "data"
    folder.mkdir()
    os.chmod(folder, 0o755)
    _use(monkeypatch, folder)
    store.prepare_database_file()
    assert stat.S_IMODE(folder.stat().st_mode) == 0o700
    assert stat.S_IMODE((folder / "conversations.sqlite3").stat().st_mode) == 0o600


def test_linked_data_folder_is_still_refused(monkeypatch, tmp_path):
    (tmp_path / "real").mkdir()
    link = tmp_path / "data"
    link.symlink_to(tmp_path / "real")
    _use(monkeypatch, link)
    with pytest.raises(RuntimeError):
        store.prepare_database_file()


def test_splash_works_without_a_key_file(monkeypatch, tmp_path):
    from app.providers import splash as provider
    from app.services import native
    monkeypatch.setattr(provider, "KEY_FILE", tmp_path / "none")
    monkeypatch.setattr(native, "KEY_FILE", tmp_path / "none")
    assert "authorization" not in provider.splash.client().headers
    assert native.splash_headers() == {}
    (tmp_path / "key").write_text("abc\n")
    monkeypatch.setattr(provider, "KEY_FILE", tmp_path / "key")
    monkeypatch.setattr(native, "KEY_FILE", tmp_path / "key")
    assert provider.splash.client().headers["authorization"] == "Bearer abc"
    assert native.splash_headers() == {"Authorization": "Bearer abc"}


def test_stopped_engine_says_how_to_start_it(monkeypatch, tmp_path):
    from app.monitoring import services
    from app.services import engine_install as ei
    monkeypatch.setattr(ei, "app_path", lambda e: None)
    monkeypatch.setattr(ei, "cli_path", lambda e: tmp_path / e)
    monkeypatch.setattr(services, "discover", lambda: {})
    assert ei.launch("splash")["command"].startswith("splash serve --model ")
    monkeypatch.setattr(services, "discover", lambda: {"splash": {"id": "splash", "label": "com.local.splash", "domain": "system"}})
    assert ei.launch("splash") == {"how": "service", "service": "splash", "system": True}
    from app.services import engine_updates
    monkeypatch.setattr(engine_updates, "processes", lambda e: [])     # not what runs on this computer
    monkeypatch.setattr(ei, "app_path", lambda e: tmp_path)
    assert ei.launch("splash") == {"how": "app", "open": False}


def test_engine_of_another_account_is_not_offered(monkeypatch, tmp_path):
    from app.monitoring import services
    from app.services import engine_install as ei
    program = tmp_path / "splash"
    program.write_text('#!/bin/bash\nexec "/opt/homebrew/opt/splash/libexec/bin/python" /opt/homebrew/opt/splash/x.py "$@"\n')
    assert ei.usable(program)                      # paths that do not exist are not a permission problem
    real = ei.Path.stat

    def stat(self, **kw):
        if str(self).startswith("/opt/homebrew"):
            raise PermissionError(13, "Permission denied")
        return real(self, **kw)
    monkeypatch.setattr(ei.Path, "stat", stat)
    assert not ei.usable(program)
    monkeypatch.setattr(ei, "app_path", lambda e: None)
    monkeypatch.setattr(ei.shutil, "which", lambda n, path=None: str(program))
    monkeypatch.setattr(services, "discover", lambda: {"splash": {
        "id": "splash", "label": "com.local.splash", "domain": "system", "user": "someone-else"}})
    assert ei.launch("splash") is None and not ei.installed("splash")


def test_programs_started_by_the_service_do_not_get_its_python_path(monkeypatch):
    from app import serve
    monkeypatch.setenv("PYTHONPATH", "/app/backend:/app/site-packages")
    kept = serve.take_python_path()
    assert "PYTHONPATH" not in os.environ
    assert serve.restart_env(kept)["PYTHONPATH"] == "/app/backend:/app/site-packages"    # a restart needs it
    assert "PYTHONPATH" not in serve.restart_env(serve.take_python_path())


def test_update_installs_packages_into_the_app_environment(monkeypatch):
    from app.services import voice
    from app.system import updates
    monkeypatch.setattr(voice, "target_python", lambda: "/app/.venv/bin/python")
    monkeypatch.setattr(voice, "_uv", lambda: "/bin/uv")
    assert updates.pip_command()[:5] == ["/bin/uv", "pip", "install", "--python", "/app/.venv/bin/python"]
    monkeypatch.setattr(voice, "_uv", lambda: None)
    assert updates.pip_command()[:4] == ["/app/.venv/bin/python", "-m", "pip", "install"]
