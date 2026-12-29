"""Linux VM sandbox: falls back to macOS sandbox, runs commands through `container`, cleans up."""
import asyncio

import pytest

from app.agents import tools, vm


@pytest.fixture
def fake(tmp_path, monkeypatch):
    calls = []
    state = {"image": True, "nets": "default laios-offline"}

    async def runner(argv, stdin, timeout):
        calls.append((argv, stdin))
        sub = argv[1:3]
        if sub == ["system", "status"]:
            return 0, "running"
        if sub == ["system", "version"]:
            return 0, "container 1.0.0"
        if sub == ["image", "inspect"]:
            return (0, "{}") if state["image"] else (1, "not found")
        if sub == ["network", "list"]:
            return 0, state["nets"]
        if argv[1] == "exec":
            if "--env-file" in argv:
                env = open(argv[argv.index("--env-file") + 1]).read()
                return 0, "env:" + env
            return 0, "hello from linux" if stdin is None else "py:" + stdin
        return 0, ""
    monkeypatch.setattr(vm, "SETTINGS_FILE", tmp_path / "vm.json")
    monkeypatch.setattr(vm, "runner", runner)
    monkeypatch.setenv("LOCAL_AI_CONTAINER_CLI", "/fake/container")
    vm._status_cache.update(at=0, value=None)
    vm._vms.clear()
    yield type("F", (), {"calls": calls, "state": state})
    vm._vms.clear()
    vm._status_cache.update(at=0, value=None)


def test_runs_in_vm_and_stops(fake, tmp_path):
    ws = tmp_path / "ws"
    ws.mkdir()
    agent = {"id": "developer", "network": False}
    out = asyncio.run(tools.execute("run_shell", {"command": "uname -a"}, agent, str(ws)))
    assert "(Linux sandbox)" in out and "hello from linux" in out
    start = next(a for a, _ in fake.calls if a[1] == "run")
    assert f"{ws.resolve()}:/workspace" in start and "--no-dns" in start and "laios-offline" in start
    assert start[-2:] == ["sleep", "infinity"]
    out = asyncio.run(tools.execute("run_python", {"code": "print(1)"}, agent, str(ws)))
    assert "py:print(1)" in out
    assert sum(1 for a, _ in fake.calls if a[1] == "run") == 1          # same VM reused
    asyncio.run(vm.stop_workspace(str(ws)))
    assert not vm._vms and any(a[1] == "delete" for a, _ in fake.calls)


def test_secrets_via_env_file_not_argv(fake, tmp_path):
    code, text = asyncio.run(vm.execute("shell", "env", str(tmp_path), 30, extra_env={"API_TOKEN": "s3cret"}))
    assert "API_TOKEN=s3cret" in text
    assert not any("s3cret" in " ".join(a) for a, _ in fake.calls)
    assert not list(tmp_path.glob("laios-env-*"))


def test_fallbacks(fake, tmp_path):
    fake.state["image"] = False                       # image not downloaded: macOS sandbox in auto mode
    assert asyncio.run(vm.use_vm()) is False
    vm.save_settings({**vm.settings(), "mode": "on"})
    vm._status_cache["at"] = 0
    with pytest.raises(vm.VmError):
        asyncio.run(vm.use_vm())
    fake.state["image"] = True
    vm.save_settings({**vm.settings(), "mode": "off"})
    vm._status_cache["at"] = 0
    assert asyncio.run(vm.use_vm()) is False
    # no offline network (older macOS) and no internet wanted: auto mode falls back
    vm.save_settings({**vm.settings(), "mode": "auto"})
    fake.state["nets"] = "default"
    vm._status_cache["at"] = 0
    assert asyncio.run(tools.in_linux_vm("shell", "ls", str(tmp_path), 30, False, {})) is None
    out = asyncio.run(tools.in_linux_vm("shell", "ls", str(tmp_path), 30, True, {}))
    assert out.startswith("exit code 0 (Linux sandbox)")


def test_try_shows_inside_and_deletes_the_vm(fake, tmp_path, monkeypatch):
    from types import SimpleNamespace
    monkeypatch.setattr(vm, "TMP_DIR", str(tmp_path))
    req = SimpleNamespace(state=SimpleNamespace(principal={"role": "admin"}))
    out = asyncio.run(vm.post_try(req))
    assert out["ok"] and out["output"] == "hello from linux"
    run_argv = next(a for a, _ in fake.calls if a[1] == "run")
    assert "--no-dns" in run_argv and any(x.endswith(":/workspace") for x in run_argv)
    assert any(a[1] == "delete" for a, _ in fake.calls[-2:]) and not vm._vms
    assert not list(tmp_path.glob("laios-sandbox-try-*"))
    st = asyncio.run(vm.status(True))
    assert st["vms"] == []
