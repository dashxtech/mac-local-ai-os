"""Connection to the helper app ("Mac Local AI OS Helper").

The helper is a small native app (mission-control/mac-helper, Swift). It alone
has the macOS permissions (Accessibility, Screen Recording, Microphone), so
Python never needs them. Both sides talk JSON lines over a Unix socket in a
0700 folder; the first line must carry a key kept in the config folder, which
sandboxed agent commands cannot read.

    -> {"id": 1, "op": "snapshot", ...}      <- {"id": 1, "ok": true, "result": {...}}
                                             <- {"event": "stop"}
"""
import asyncio
import hashlib
import json
import logging
import os
import platform
import secrets
import shutil
import subprocess
import sys
from pathlib import Path

from app.core.config import BASE_DIR, CONFIG_DIR, DATA_DIR

log = logging.getLogger("maccontrol")

SOURCE = BASE_DIR / "mac-helper"
SUPPORT = Path(os.environ.get("LOCAL_AI_HELPER_DIR",
                              Path.home() / "Library/Application Support/Mac Local AI OS")).expanduser()
APP = SUPPORT / "Mac Local AI OS Helper.app"
SOCKET = SUPPORT / "helper.sock"
KEY_FILE = CONFIG_DIR / "mac-helper-key"
STAMP = SUPPORT / "helper-build.txt"
LOG = DATA_DIR / "mac-helper-build.log"
MAX_LINE = 24 * 1024 * 1024
PROTOCOL = 1


class HelperError(Exception):
    def __init__(self, message, code="error"):
        super().__init__(message)
        self.code = code


def supported():
    return sys.platform == "darwin"


def source_hash():
    h = hashlib.sha256()
    for f in sorted(SOURCE.rglob("*")):
        if f.is_file() and f.suffix in (".swift", ".sh", ".plist"):
            h.update(f.name.encode() + b"\0" + f.read_bytes())
    return h.hexdigest()[:16]


def installed():
    return (APP / "Contents/MacOS/MacLocalAIOSHelper").exists()


def outdated():
    try:
        return STAMP.read_text().strip() != source_hash()
    except OSError:
        return True


def key():
    """The shared key; made on first use."""
    try:
        value = KEY_FILE.read_text().strip()
        if len(value) >= 64:
            return value
    except OSError:
        pass
    value = secrets.token_hex(32)
    KEY_FILE.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    fd = os.open(KEY_FILE, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        f.write(value + "\n")
    os.chmod(KEY_FILE, 0o600)
    return value


def build():
    """Compile the helper with Apple's Swift compiler (Command Line Tools). Blocking."""
    if not supported():
        raise HelperError("Mac control works only on a Mac")
    if int((platform.mac_ver()[0] or "0").split(".")[0] or 0) < 14:
        raise HelperError("Mac control needs macOS 14 or newer")
    if not shutil.which("swiftc"):
        raise HelperError("Apple's Swift compiler is missing. Run xcode-select --install in Terminal, then try again.")
    SUPPORT.mkdir(mode=0o700, parents=True, exist_ok=True)
    os.chmod(SUPPORT, 0o700)
    LOG.parent.mkdir(parents=True, exist_ok=True)
    stamp = source_hash()
    r = subprocess.run(["/bin/zsh", str(SOURCE / "build.sh"), str(APP)], capture_output=True, text=True, timeout=600)
    LOG.write_text((r.stdout or "") + (r.stderr or ""))
    if r.returncode != 0:
        lines = [ln for ln in (r.stderr or r.stdout or "").splitlines() if "error" in ln.lower()]
        raise HelperError("Building the helper failed: " + (lines[0] if lines else "see data/mac-helper-build.log")[:300])
    STAMP.write_text(stamp)


class Bridge:
    def __init__(self):
        self.reader = self.writer = None
        self.pending = {}
        self.next_id = 0
        self.on_event = None      # async fn(dict)
        self.hello = {}
        self._tasks = set()
        self._read_task = None
        self._write_lock = asyncio.Lock()

    @property
    def connected(self):
        return self.writer is not None and not self.writer.is_closing()

    async def connect(self):
        reader, writer = await asyncio.open_unix_connection(str(SOCKET), limit=MAX_LINE)
        writer.write((json.dumps({"hello": key(), "protocol": PROTOCOL}) + "\n").encode())
        await writer.drain()
        try:
            line = await asyncio.wait_for(reader.readline(), 5)
            hello = json.loads(line or b"{}")
        except (asyncio.TimeoutError, ValueError):
            hello = {}
        if not hello.get("ok"):
            writer.close()
            raise HelperError(hello.get("error") or "The helper refused the connection")
        self.reader, self.writer, self.hello = reader, writer, hello
        self._read_task = asyncio.create_task(self._read())

    async def _read(self):
        try:
            while True:
                line = await self.reader.readline()
                if not line:
                    break
                try:
                    msg = json.loads(line)
                except ValueError:
                    continue
                if msg.get("event"):
                    if self.on_event:
                        t = asyncio.create_task(self._event(msg))
                        self._tasks.add(t)
                        t.add_done_callback(self._tasks.discard)
                    continue
                fut = self.pending.pop(msg.get("id"), None)
                if fut and not fut.done():
                    if msg.get("ok"):
                        fut.set_result(msg.get("result") or {})
                    else:
                        fut.set_exception(HelperError(str(msg.get("error") or "The helper reported a problem")[:400],
                                                      str(msg.get("code") or "error")))
        except (OSError, ValueError, asyncio.IncompleteReadError) as exc:
            log.warning("helper connection: %s", exc)
        finally:
            self._drop()

    async def _event(self, msg):
        try:
            await self.on_event(msg)
        except Exception:  # noqa: BLE001
            log.exception("helper event failed")

    def _drop(self):
        w, self.reader, self.writer = self.writer, None, None
        if w:
            w.close()
        for fut in self.pending.values():
            if not fut.done():
                fut.set_exception(HelperError("The helper stopped", "gone"))
        self.pending.clear()

    async def request(self, op, timeout=20, **params):
        if not self.connected:
            raise HelperError("Mac control is not running. Turn it on in Settings > Mac control.", "off")
        self.next_id += 1
        rid = self.next_id
        fut = asyncio.get_running_loop().create_future()
        self.pending[rid] = fut
        try:
            async with self._write_lock:
                self.writer.write((json.dumps({**params, "id": rid, "op": op}) + "\n").encode())
                await self.writer.drain()
            return await asyncio.wait_for(fut, timeout)
        except asyncio.TimeoutError:
            raise HelperError("The app did not answer in time", "timeout")
        except OSError as exc:
            raise HelperError(f"The helper stopped ({exc})", "gone")
        finally:
            self.pending.pop(rid, None)

    async def close(self):
        if self._read_task:
            self._read_task.cancel()
            await asyncio.gather(self._read_task, return_exceptions=True)
            self._read_task = None
        self._drop()


bridge = Bridge()


async def launch():
    """Start the helper as its own app (so macOS asks for *its* permissions)."""
    SUPPORT.mkdir(mode=0o700, parents=True, exist_ok=True)
    key()
    proc = await asyncio.create_subprocess_exec(
        "/usr/bin/open", "-g", "-a", str(APP), "--args", "--socket", str(SOCKET), "--key", str(KEY_FILE),
        stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.PIPE)
    _, err = await proc.communicate()
    if proc.returncode != 0:
        raise HelperError("Could not start the helper: " + err.decode(errors="replace").strip()[-200:])
