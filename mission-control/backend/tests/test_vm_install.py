"""Ticking "Linux sandbox" installs Apple's signed container tool (signature checked)."""
import asyncio

import pytest

from app.agents import vm

REL = {"tag_name": "1.6.1", "assets": [
    {"name": "container-1.6.1-installer-signed.pkg",
     "browser_download_url": "https://github.com/apple/container/releases/download/1.6.1/container-1.6.1-installer-signed.pkg"}]}
APPLE = ("Package \"x.pkg\":\n   Status: signed by a developer certificate issued by Apple for distribution\n"
         "   1. Developer ID Installer: Apple Inc. (XXXX)")


@pytest.fixture
def env(tmp_path, monkeypatch):
    calls, state = [], {"sig": APPLE, "install": (0, "installer: The install was successful."), "tool": None}

    async def fetch(url):
        calls.append(("fetch", url))
        return REL if url == vm.RELEASES else b"PKG"

    def run(argv):
        calls.append(("run", argv))
        if argv[0].endswith("pkgutil"):
            return 0, state["sig"]
        code, text = state["install"]
        if code == 0:
            state["tool"] = str(tmp_path / "container")
        return code, text

    async def prepare():
        calls.append(("prepare",))

    monkeypatch.setattr(vm, "FETCH", fetch)
    monkeypatch.setattr(vm, "RUNNER", run)
    monkeypatch.setattr(vm, "TMP_DIR", str(tmp_path))
    monkeypatch.setattr(vm, "cli", lambda: state["tool"])
    monkeypatch.setattr(vm, "prepare", prepare)
    vm.INSTALL.update(running=False, step=None, error=None, version=None)
    yield type("E", (), {"calls": calls, "state": state, "dir": tmp_path})
    vm.INSTALL.update(running=False, step=None, error=None, version=None)


def test_installs_signed_pkg_with_password_dialog(env):
    asyncio.run(vm.install_tool())
    assert vm.INSTALL["error"] is None and vm.INSTALL["step"] == "Ready" and vm.INSTALL["version"] == "1.6.1"
    osa = [c[1] for c in env.calls if c[0] == "run" and c[1][0] == "/usr/bin/osascript"][0]
    assert "with administrator privileges" in " ".join(osa) and osa[-1].endswith("installer-signed.pkg")
    assert ("prepare",) in env.calls
    assert not list(env.dir.rglob("*.pkg"))          # installer removed after use
    assert "/Documents/" not in osa[-1]


def test_refuses_unsigned_pkg(env):
    env.state["sig"] = "Status: no signature"
    asyncio.run(vm.install_tool())
    assert "not signed by Apple" in vm.INSTALL["error"]
    assert not [c for c in env.calls if c[0] == "run" and c[1][0] == "/usr/bin/osascript"]


def test_refuses_foreign_download_url(env, monkeypatch):
    bad = {"tag_name": "9", "assets": [{"name": "x-installer-signed.pkg", "browser_download_url": "https://evil.example/x.pkg"}]}

    async def fetch(url):
        return bad
    monkeypatch.setattr(vm, "FETCH", fetch)
    asyncio.run(vm.install_tool())
    assert "not found" in vm.INSTALL["error"]


def test_cancelled_password_dialog(env):
    env.state["install"] = (1, "execution error: User canceled. (-128)")
    asyncio.run(vm.install_tool())
    assert "cancelled" in vm.INSTALL["error"] and vm.INSTALL["running"] is False


def test_installer_error_is_readable(env):
    env.state["install"] = (1, ": execution error: installer: Error - the package path specified was invalid: 'x.pkg'. (1)")
    asyncio.run(vm.install_tool())
    assert vm.INSTALL["error"] == "Not installed: installer: Error - the package path specified was invalid: 'x.pkg'."
