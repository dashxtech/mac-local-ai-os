"""Shared test setup."""
import os
import tempfile
from pathlib import Path

# Before any test loads the app: every test run, also of a single file, works in
# temporary folders and never touches the real data or settings of this Mac.
_tmp = Path(tempfile.mkdtemp(prefix="local-ai-test-"))
for _name, _var in (("data", "LOCAL_AI_DATA_DIR"), ("config", "LOCAL_AI_CONFIG_DIR")):
    (_tmp / _name).mkdir(mode=0o700)
    os.environ[_var] = str(_tmp / _name)

import pytest  # noqa: E402


@pytest.fixture(autouse=True)
def _no_real_tunnel(monkeypatch):
    # The Mac running the tests may have the DashX agent or Tailscale installed;
    # tests that need a tunnel switch it on themselves.
    from app.services import remote_access
    monkeypatch.setattr(remote_access, "tunnel_installed", lambda mode: False)
    monkeypatch.setattr(remote_access, "_STRICT", {"at": 0.0, "value": None})


@pytest.fixture(autouse=True)
def _no_real_weather(monkeypatch):
    # no network in tests: the weather service finds no place unless a test says otherwise
    import httpx
    from app.services import weather
    monkeypatch.setattr(weather, "TRANSPORT", httpx.MockTransport(lambda req: httpx.Response(200, json={})))


@pytest.fixture(autouse=True)
def _own_sign_in_log(tmp_path, monkeypatch):
    # every test gets an empty sign-in log of its own
    from app.services import sessions
    monkeypatch.setattr(sessions, "FILE", tmp_path / "sign-ins.json")
    sessions.reset()
    yield
    sessions.reset()


@pytest.fixture(autouse=True)
def _own_image_folder(tmp_path, monkeypatch):
    from app.services import images
    monkeypatch.setattr(images, "IMAGE_DIR", tmp_path / "images")


@pytest.fixture(autouse=True)
def _own_memory(tmp_path, monkeypatch):
    """Memory about the user lives in the test's folder; no background learning
    unless a test asks for it."""
    from app.services import user_memory
    monkeypatch.setattr(user_memory, "FILE", tmp_path / "user-memory.json")
    monkeypatch.setattr(user_memory, "learn_later", lambda *a, **k: None)


@pytest.fixture(autouse=True)
def _own_automations(tmp_path, monkeypatch):
    from app.services import automations
    monkeypatch.setattr(automations, "FILE", tmp_path / "automations.json")
    monkeypatch.setattr(automations, "RUNS_FILE", tmp_path / "automation-runs.json")
    automations._running.clear()
    automations._watch.clear()
    automations._pending_failures.clear()
    automations._hook_hits.clear()


@pytest.fixture(autouse=True)
def _own_config_history(tmp_path, monkeypatch):
    from app.services import configurator
    monkeypatch.setattr(configurator, "FILE", tmp_path / "config-changes.json")
    monkeypatch.setattr(configurator, "JUDGE", None)


@pytest.fixture(autouse=True)
def _own_task_allow(tmp_path, monkeypatch):
    from app.agents import task_allow
    monkeypatch.setattr(task_allow, "FILE", tmp_path / "task-allow.json")


@pytest.fixture(autouse=True)
def _own_mac_control(tmp_path, monkeypatch):
    """Mac control is off, with files of its own, and never starts the real helper."""
    from app.maccontrol import bridge, control, recordings, settings
    monkeypatch.setenv("LOCAL_AI_NO_MAC_CONTROL", "1")
    monkeypatch.setattr(settings, "FILE", tmp_path / "mac-control.json")
    monkeypatch.setattr(recordings, "FILE", tmp_path / "mac-recordings.json")
    monkeypatch.setattr(recordings, "replay", None)
    monkeypatch.setattr(recordings, "draft", None)
    monkeypatch.setattr(control, "session", None)
    monkeypatch.setattr(bridge, "KEY_FILE", tmp_path / "mac-helper-key")


@pytest.fixture(autouse=True)
def _own_model_catalog(tmp_path, monkeypatch):
    # no background check of the CLIs' model lists, and an empty list per test
    from app.providers import model_catalog
    monkeypatch.setenv("LOCAL_AI_NO_MODEL_CATALOG", "1")
    monkeypatch.setattr(model_catalog, "FILE", tmp_path / "model-catalog.json")
    monkeypatch.setattr(model_catalog, "_locks", {})


@pytest.fixture(autouse=True)
def _own_methods(tmp_path, monkeypatch):
    from app.agents import methods
    monkeypatch.setattr(methods, "FILE", tmp_path / "methods.json")


@pytest.fixture(autouse=True)
def _no_assistant_name(tmp_path, monkeypatch):
    """Exact-prompt tests see no identity line; tests of the name switch it on."""
    from app.services import assistant
    f = tmp_path / "assistant.json"
    f.write_text('{"enabled": false, "agents": false}')
    monkeypatch.setattr(assistant, "SETTINGS_FILE", f)


@pytest.fixture(autouse=True)
def _fresh_page_cache():
    # pages read by agents are cached for a few minutes; tests start empty
    from app.agents import tools
    tools._page_cache.clear()


@pytest.fixture(autouse=True)
def _fresh_backup_models(tmp_path, monkeypatch):
    """Engines marked as out of their plan limit, and the chat backup list,
    start empty in every test."""
    from app.agents import llm
    from app.services import chat_backups
    llm.OUT.clear()
    monkeypatch.setattr(chat_backups, "_file", lambda: tmp_path / "chat-backups.json")
    yield
    llm.OUT.clear()


@pytest.fixture(autouse=True)
def _own_engine_updates(tmp_path, monkeypatch):
    # no background check for new engine versions; engines of the Mac running the tests are not seen
    from app.services import engine_updates
    monkeypatch.setenv("LOCAL_AI_NO_ENGINE_UPDATES", "1")
    monkeypatch.setattr(engine_updates, "FILE", tmp_path / "engine-updates.json")
    monkeypatch.setattr(engine_updates, "BREW_DIRS", [])
    monkeypatch.setattr(engine_updates, "_scan", {"at": 0.0, "procs": {}})
    monkeypatch.setenv("UV_TOOL_DIR", str(tmp_path / "uv-tools"))
