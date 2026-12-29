"""164K: the LAN listener follows the settings live, without a backend restart."""
import asyncio
import shutil
import socket
import ssl
import urllib.request

import pytest

from app import serve
from app.services import lan

pytestmark = pytest.mark.skipif(not shutil.which("openssl"), reason="needs openssl")


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def reachable(port):
    ctx = ssl.create_default_context()
    ctx.check_hostname, ctx.verify_mode = False, ssl.CERT_NONE
    try:
        return urllib.request.urlopen(f"https://127.0.0.1:{port}/api/v1/info",
                                      context=ctx, timeout=3).status == 200
    except OSError:
        return False


def test_listener_starts_moves_and_stops(tmp_path, monkeypatch):
    monkeypatch.setattr(lan, "TLS_DIR", tmp_path / "tls")
    state = {"enabled": False, "port": free_port(), "hosts": ["127.0.0.1"]}
    monkeypatch.setattr(lan, "settings", lambda: dict(state))
    lan.generate_certificate(["127.0.0.1"])

    async def scenario():
        c = serve.LanController()
        assert (await c.apply())["port"] is None
        state["enabled"] = True
        assert (await c.apply())["port"] == state["port"]
        assert await asyncio.to_thread(reachable, state["port"])
        old, state["port"] = state["port"], free_port()
        await c.apply()
        assert await asyncio.to_thread(reachable, state["port"])
        assert not await asyncio.to_thread(reachable, old)
        with socket.socket() as busy:
            busy.bind(("0.0.0.0", 0))
            busy.listen()
            state["port"] = busy.getsockname()[1]
            assert "Could not listen" in (await c.apply())["error"]
        state["enabled"] = False
        assert await c.apply() == {"port": None, "error": None}

    asyncio.run(scenario())
