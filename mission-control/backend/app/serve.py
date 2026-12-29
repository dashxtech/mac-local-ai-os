"""Start the backend: always on 127.0.0.1:8090 (plain HTTP, this Mac);
when LAN access is enabled (Security page) also on 0.0.0.0:<port> with
TLS, in the same process so locks and state are shared.

The LAN listener is started, stopped and restarted live when the LAN settings
or the certificate change, so no backend restart is needed.

    .venv/bin/python -m app.serve
"""
import asyncio
import contextlib
import os
import sys
import threading
import time
import traceback

import uvicorn

from app.services import lan, lifecycle

# Live views (agent events, telemetry) keep connections open forever; on Ctrl+C
# they get this many seconds, then they are closed so the backend always quits.
SHUTDOWN_WAIT = 2
# One line per request floods the terminal; LOCAL_AI_ACCESS_LOG=1 turns it on.
ACCESS_LOG = os.environ.get("LOCAL_AI_ACCESS_LOG") == "1"


class MainServer(uvicorn.Server):
    """Ctrl+C always quits: the first press shuts down cleanly (open live views
    get SHUTDOWN_WAIT seconds), and if anything still hangs the process ends a
    few seconds later anyway. A second press quits at once."""
    presses = 0

    def handle_exit(self, sig, frame):
        MainServer.presses += 1
        if MainServer.presses >= 2:
            print("\nForced quit.", flush=True)
            os._exit(130)
        lifecycle.STOPPING = True
        threading.Thread(target=_hard_stop_later, daemon=True).start()
        super().handle_exit(sig, frame)


def _hard_stop_later(delay=SHUTDOWN_WAIT + 6):
    time.sleep(delay)
    print("\nShutdown took too long; quitting.", flush=True)
    os._exit(0)


class LanController:
    def __init__(self):
        self.server = None
        self.task = None
        self.running = None  # (port, cert mtime) of the running listener
        self.lock = asyncio.Lock()

    def desired(self):
        cfg = lan.settings()
        if not cfg["enabled"] or not lan.has_certificate():
            return None
        crt, _, _ = lan.cert_files()
        return cfg["port"], crt.stat().st_mtime_ns

    async def stop(self):
        if self.server:
            self.server.should_exit = True
            with contextlib.suppress(BaseException):
                await asyncio.wait_for(self.task, 10)
        self.server = self.task = self.running = None
        lan.LISTENING.update(port=None, error=None)

    async def apply(self):
        """Bring the LAN listener in line with the saved settings."""
        async with self.lock:
            want = self.desired()
            if want is not None and want == self.running and self.task and not self.task.done():
                return lan.LISTENING
            await self.stop()
            if want is None:
                cfg = lan.settings()
                if cfg["enabled"]:
                    lan.LISTENING["error"] = "No certificate yet"
                return lan.LISTENING
            port = want[0]
            crt, key, _ = lan.cert_files()
            server = uvicorn.Server(uvicorn.Config(
                "app.main:app", host="0.0.0.0", port=port,
                ssl_certfile=str(crt), ssl_keyfile=str(key),
                lifespan="off", log_level="info", access_log=ACCESS_LOG,
                timeout_graceful_shutdown=SHUTDOWN_WAIT))
            # The main server owns Ctrl+C handling.
            server.install_signal_handlers = lambda: None  # older uvicorn
            server.capture_signals = contextlib.nullcontext  # newer uvicorn

            async def run():
                with contextlib.suppress(SystemExit):
                    await server.serve()

            task = asyncio.create_task(run())
            for _ in range(100):  # wait up to 5 s for bind
                if server.started or task.done():
                    break
                await asyncio.sleep(0.05)
            if server.started:
                self.server, self.task, self.running = server, task, want
                lan.LISTENING.update(port=port, error=None)
                hosts = lan.settings()["hosts"] or ["this-mac.local"]
                print(f"LAN access: https://{hosts[0]}:{port}")
            else:
                server.should_exit = True
                with contextlib.suppress(BaseException):
                    await asyncio.wait_for(task, 5)
                lan.LISTENING.update(port=None, error=f"Could not listen on port {port} (in use?)")
                print(f"LAN access: {lan.LISTENING['error']}")
            return lan.LISTENING


async def main():
    # 169J: a restore staged from the Backups page is applied before any database opens.
    from app.monitoring import backups
    restored = backups.apply_pending_restore()
    if restored:
        print(f"Restored backup {restored['restored']} (previous data kept in {restored['previous_data']})")
    # 171H: first start of a new version: keep a copy of every database before upgrading it
    from app.system import database
    upgraded = database.on_startup()
    if upgraded and upgraded.get("from"):
        print(f"Updated {upgraded['from']} -> {upgraded['to']}; databases copied to {upgraded['backup']['folder'] if upgraded['backup'] else '-'}")

    port = int(os.environ.get("LOCAL_AI_PORT", "8090"))
    main_server = MainServer(uvicorn.Config(
        "app.main:app", host="127.0.0.1", port=port, log_level="info",
        access_log=ACCESS_LOG, timeout_graceful_shutdown=SHUTDOWN_WAIT))
    controller = LanController()
    lan.APPLY = controller.apply
    restart = {"requested": False}

    def request_restart():
        restart["requested"] = True
        main_server.should_exit = True
    lifecycle.RESTART = request_restart

    def request_stop():
        main_server.should_exit = True
    lifecycle.STOP = request_stop

    main_task = asyncio.create_task(main_server.serve())
    while not main_server.started and not main_task.done():
        await asyncio.sleep(0.05)
    if main_server.started:
        await controller.apply()

    try:
        await main_task
    except BaseException:  # noqa: BLE001 - Ctrl+C lands here too, after a clean shutdown
        if not main_server.started and not MainServer.presses:
            traceback.print_exc()       # the reason has to be in the log
    await controller.stop()
    if restart["requested"]:
        return "restart"
    return "stopped" if main_server.started or MainServer.presses else "failed"


def _wait_for_free_port():
    """Background service: if a copy started in Terminal still holds the port,
    wait until it stops, then take over."""
    import socket
    port = int(os.environ.get("LOCAL_AI_PORT", "8090"))
    told = False
    while True:
        with socket.socket() as s:
            s.settimeout(1)
            if s.connect_ex(("127.0.0.1", port)) != 0:
                return
        if not told:
            print(f"Port {port} is in use (app open in Terminal?). Waiting for it to stop…", flush=True)
            told = True
        time.sleep(5)


def take_python_path(env=os.environ):
    """The background service finds its packages through PYTHONPATH. Python has read it by
    now, so take it out: programs started from here (Splash, command line tools, the
    user's own Python) would otherwise load this app's packages instead of theirs."""
    return env.pop("PYTHONPATH", None)


def restart_env(python_path):
    from app.services.engine_autostart import RESTARTED
    return {**os.environ, RESTARTED: "1", **({"PYTHONPATH": python_path} if python_path else {})}


if __name__ == "__main__":
    python_path = take_python_path()
    if os.environ.get("LOCAL_AI_SERVICE") == "1":
        _wait_for_free_port()
    result = "stopped"
    try:
        result = asyncio.run(main())
    except (KeyboardInterrupt, asyncio.CancelledError):
        pass  # Ctrl+C: uvicorn already shut down cleanly
    if result == "restart":
        print("Restarting backend…", flush=True)
        os.execve(sys.executable, [sys.executable, "-m", "app.serve"], restart_env(python_path))
    # Leftover worker threads (a sensor read, a CLI call) must not keep the
    # terminal waiting: everything is saved, so leave now.
    # launchd starts the service again only after an error: a start that failed (for
    # example code changed while it reloaded) must not look like a clean stop.
    print("Backend did not start." if result == "failed" else "Backend stopped.", flush=True)
    sys.stderr.flush()
    os._exit(1 if result == "failed" else 0)
