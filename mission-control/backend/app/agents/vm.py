"""Linux VM sandbox for agent commands (Apple's `container` tool).

On a Mac with Apple's open source `container` CLI (Apple Silicon; networks
need macOS 26), run_shell and run_python can run inside a small Linux
virtual machine instead of on the Mac itself:

* one VM per agent workspace, started on the first command and kept while
  the task runs, so packages installed by one step are there for the next;
* only the task's workspace folder is shared with it (as /workspace);
  nothing else from the Mac is visible: no home folder, Keychain, ~/.ssh or
  app data;
* internet only when the agent's Network switch is on; otherwise the VM is
  on a host-only network with no DNS;
* the VM is deleted when the task ends or after 15 idle minutes;
* secrets the agent may use go in through a temporary env file (0600),
  never on a command line.

Mode (Tools › Linux sandbox): off | auto (use it when the tool and
the Linux image are ready, else the macOS sandbox) | on (refuse to run
commands without it). Without `container` everything falls back to the
existing macOS sandbox (sandbox-exec), so it works on every Mac.
"""
import asyncio
import contextlib
import hashlib
import json
import os
import re
import shutil
import sys
import tempfile
import time
from pathlib import Path

from app.core.config import DATA_DIR

SETTINGS_FILE = DATA_DIR / "vm-sandbox.json"
DEFAULTS = {"mode": "auto", "image": "docker.io/library/python:3.13-slim", "cpus": 2, "memory": "2G"}
OFFLINE_NET = "laios-offline"
IDLE_SECONDS = 900
PREFIX = "laios-agent-"
CANDIDATES = ["/usr/local/bin/container", "/opt/homebrew/bin/container"]

runner = None            # tests: async fn(argv, stdin, timeout) -> (code, text)
_vms = {}                # key -> {"name", "used", "network"}
_lock = asyncio.Lock()
_pull = {"running": False, "error": None, "done_at": None}
_status_cache = {"at": 0, "value": None}


class VmError(Exception):
    pass


def settings():
    try:
        raw = json.loads(SETTINGS_FILE.read_text())
        raw = raw if isinstance(raw, dict) else {}
    except (OSError, ValueError):
        raw = {}
    s = {**DEFAULTS, **{k: raw[k] for k in DEFAULTS if k in raw}}
    if s["mode"] not in ("off", "auto", "on"):
        s["mode"] = "auto"
    return s


def save_settings(s):
    SETTINGS_FILE.parent.mkdir(parents=True, exist_ok=True)
    tmp = SETTINGS_FILE.with_suffix(".tmp")
    tmp.write_text(json.dumps({k: s[k] for k in DEFAULTS}, indent=1))
    os.replace(tmp, SETTINGS_FILE)


def cli():
    env = os.environ.get("LOCAL_AI_CONTAINER_CLI")
    if env:
        return env if Path(env).exists() or runner else None
    for c in CANDIDATES:
        if Path(c).exists():
            return c
    return shutil.which("container")


async def run(argv, stdin=None, timeout=60):
    if runner is not None:
        return await runner(argv, stdin, timeout)
    proc = await asyncio.create_subprocess_exec(
        *argv, stdin=asyncio.subprocess.PIPE if stdin is not None else asyncio.subprocess.DEVNULL,
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT, start_new_session=True)
    try:
        out, _ = await asyncio.wait_for(proc.communicate(stdin.encode() if stdin is not None else None), timeout)
    except BaseException:
        with contextlib.suppress(ProcessLookupError):
            proc.kill()
        await proc.wait()
        raise
    return proc.returncode, out.decode(errors="replace")


async def status(fresh=False):
    """What the Tools page shows: is the tool there, running, image pulled."""
    if not fresh and _status_cache["value"] and time.monotonic() - _status_cache["at"] < 20:
        return {**_status_cache["value"], "pull": dict(_pull), "running_vms": len(_vms), "vms": vms_view()}
    s = settings()
    exe = cli()
    out = {"installed": bool(exe), "service": False, "image_ready": False, "offline_network": None,
           "version": None, "mode": s["mode"], "image": s["image"], "cpus": s["cpus"], "memory": s["memory"]}
    if exe:
        with contextlib.suppress(Exception):
            code, text = await run([exe, "system", "status"], timeout=10)
            out["service"] = code == 0
        with contextlib.suppress(Exception):
            code, text = await run([exe, "system", "version"], timeout=10)
            out["version"] = text.strip().splitlines()[-1][:120] if code == 0 and text.strip() else None
        if out["service"]:
            with contextlib.suppress(Exception):
                code, text = await run([exe, "image", "inspect", s["image"]], timeout=15)
                out["image_ready"] = code == 0
            with contextlib.suppress(Exception):
                code, text = await run([exe, "network", "list"], timeout=10)
                out["offline_network"] = code == 0 and OFFLINE_NET in text
    _status_cache.update(at=time.monotonic(), value=out)
    return {**out, "pull": dict(_pull), "running_vms": len(_vms), "vms": vms_view()}


def vms_view():
    """The VMs running now: which folder each one sees and how long it has been idle."""
    now = time.monotonic()
    return [{"name": v["name"], "workspace": v["key"].rsplit("|", 1)[0], "network": v["network"],
             "idle_seconds": int(now - v["used"]), "trial": bool(v.get("trial"))} for v in _vms.values()]


async def ready():
    st = await status()
    return st["installed"] and st["service"] and st["image_ready"]


async def use_vm():
    """True when commands should go to the VM; VmError when mode is 'on' but it is not ready."""
    mode = settings()["mode"]
    if mode == "off":
        return False
    if await ready():
        return True
    if mode == "on":
        raise VmError("The Linux sandbox is required (Tools › Linux sandbox) but is not ready: "
                      "install Apple's `container` tool, start it and download the Linux image.")
    return False


async def prepare():
    """Start the service, download the image and create the offline network (in the background)."""
    exe = cli()
    if not exe:
        raise VmError("Apple's `container` tool is not installed")
    if _pull["running"]:
        return
    _pull.update(running=True, error=None)
    try:
        code, text = await run([exe, "system", "start", "--enable-kernel-install"], timeout=300)
        if code != 0 and "already" not in text.lower():
            raise VmError("Could not start the container service: " + text.strip()[-300:])
        code, text = await run([exe, "image", "pull", settings()["image"]], timeout=1800)
        if code != 0:
            raise VmError("Could not download the Linux image: " + text.strip()[-300:])
        code, text = await run([exe, "network", "list"], timeout=20)
        if code == 0 and OFFLINE_NET not in text:
            await run([exe, "network", "create", "--internal", OFFLINE_NET], timeout=60)
        _pull["done_at"] = time.time()
    except VmError as exc:
        _pull["error"] = str(exc)
    except Exception as exc:  # noqa: BLE001
        _pull["error"] = f"{type(exc).__name__}: {exc}"[:300]
    finally:
        _pull["running"] = False
        _status_cache["at"] = 0


# ---- installing Apple's container tool ------------------------------------------------
# The user ticks "Linux sandbox" in Add-ons: the app downloads Apple's signed installer
# from Apple's GitHub releases, checks that Apple signed it, and macOS asks for the
# administrator password in its own dialog (the app never sees the password).

RELEASES = "https://api.github.com/repos/apple/container/releases/latest"
INSTALL = {"running": False, "step": None, "error": None, "version": None}
FETCH = None        # tests: async fn(url) -> bytes or dict
RUNNER = None       # tests: fn(argv) -> (code, text)
INSTALL_TASK = None
TMP_DIR = None      # tests: where the installer is downloaded (default: the system temp folder)


def can_install():
    import platform
    return (sys.platform == "darwin" and platform.machine() == "arm64") or RUNNER is not None


def _run_sync(argv, timeout=600):
    if RUNNER is not None:
        return RUNNER(argv)
    import subprocess
    p = subprocess.run(argv, capture_output=True, text=True, timeout=timeout)
    return p.returncode, (p.stdout + p.stderr)


async def _fetch(url, json_answer=False):
    if FETCH is not None:
        return await FETCH(url)
    import httpx
    async with httpx.AsyncClient(follow_redirects=True, timeout=httpx.Timeout(60, read=600)) as client:
        r = await client.get(url, headers={"Accept": "application/vnd.github+json"} if json_answer else {})
        r.raise_for_status()
        return r.json() if json_answer else r.content


def signed_by_apple(text):
    t = text.lower()
    return "signed by a developer certificate issued by apple" in t or ("apple inc" in t and "developer id installer" in t)


async def install_tool():
    """Download, verify and install Apple's `container` tool, then prepare the sandbox."""
    if INSTALL["running"]:
        return
    INSTALL.update(running=True, error=None, step="Looking up Apple's latest container release")
    try:
        if not can_install():
            raise VmError("The Linux sandbox needs a Mac with Apple silicon")
        rel = await _fetch(RELEASES, json_answer=True)
        asset = next((a for a in rel.get("assets", []) if str(a.get("name", "")).endswith("-installer-signed.pkg")), None)
        url = (asset or {}).get("browser_download_url", "")
        if not asset or not url.startswith("https://github.com/apple/container/releases/download/"):
            raise VmError("Apple's signed installer was not found in the latest release")
        INSTALL.update(version=rel.get("tag_name"), step=f"Downloading Apple container {rel.get('tag_name')}")
        data = await _fetch(url)
        # not inside Documents: macOS keeps the installer (running as root) out of the
        # user's Documents folder, and it then calls the package path "invalid"
        import tempfile
        folder = Path(tempfile.mkdtemp(prefix="laios-container-", dir=TMP_DIR))
        pkg = folder / Path(asset["name"]).name
        pkg.write_bytes(data)
        INSTALL["step"] = "Checking Apple's signature"
        code, text = await asyncio.to_thread(_run_sync, ["/usr/sbin/pkgutil", "--check-signature", str(pkg)], 60)
        if code != 0 or not signed_by_apple(text):
            pkg.unlink(missing_ok=True)
            with contextlib.suppress(OSError):
                folder.rmdir()
            raise VmError("The installer is not signed by Apple, so it was not installed")
        INSTALL["step"] = "Installing: macOS asks for your administrator password"
        script = ['on run argv',
                  'do shell script "/usr/sbin/installer -pkg " & quoted form of (item 1 of argv) & " -target /" '
                  'with prompt "Mac Local AI OS wants to install Apple container, the Linux sandbox for agents." '
                  'with administrator privileges',
                  'end run']
        argv = ["/usr/bin/osascript"] + [x for line in script for x in ("-e", line)] + [str(pkg)]
        code, text = await asyncio.to_thread(_run_sync, argv, 900)
        pkg.unlink(missing_ok=True)
        with contextlib.suppress(OSError):
            folder.rmdir()
        if code != 0:
            why = re.sub(r"^[:\s]*(execution error:\s*)?|\s*\(-?\d+\)\s*$", "", text.strip())[-200:]
            raise VmError("Not installed: " + ("you cancelled the password dialog" if "-128" in text else why))
        _status_cache["at"] = 0
        if not cli():
            raise VmError("The installer finished but the container tool was not found")
        INSTALL["step"] = "Starting the sandbox and downloading the Linux image"
        await prepare()
        if _pull.get("error"):
            raise VmError(_pull["error"])
        INSTALL["step"] = "Ready"
    except VmError as exc:
        INSTALL["error"] = str(exc)
    except Exception as exc:  # noqa: BLE001
        INSTALL["error"] = f"{type(exc).__name__}: {exc}"[:300]
    finally:
        INSTALL["running"] = False
        _status_cache["at"] = 0


def key_for(workspace, network):
    return f"{Path(workspace).resolve()}|{'net' if network else 'offline'}"


def name_for(key):
    return PREFIX + hashlib.sha256(key.encode()).hexdigest()[:12]


async def _ensure(workspace, network):
    exe = cli()
    key = key_for(workspace, network)
    async with _lock:
        vm = _vms.get(key)
        if vm:
            vm["used"] = time.monotonic()
            return vm
        s = settings()
        name = name_for(key)
        await run([exe, "delete", "--force", name], timeout=30)          # a leftover from a crash
        argv = [exe, "run", "-d", "--rm", "--name", name, "--cpus", str(s["cpus"]), "--memory", str(s["memory"]),
                "-v", f"{Path(workspace).resolve()}:/workspace", "-w", "/workspace",
                "-l", "local-ai-os=agent", "-e", "HOME=/workspace", "-e", "PYTHONDONTWRITEBYTECODE=1"]
        if not network:
            st = await status()
            if not st.get("offline_network"):
                raise VmError("No offline network for the Linux sandbox (needs macOS 26); using the macOS sandbox")
            argv += ["--network", OFFLINE_NET, "--no-dns"]
        argv += [s["image"], "sleep", "infinity"]
        code, text = await run(argv, timeout=120)
        if code != 0:
            raise VmError("The Linux VM did not start: " + text.strip()[-300:])
        vm = {"name": name, "used": time.monotonic(), "network": bool(network), "key": key}
        _vms[key] = vm
        return vm


async def execute(kind, payload, workspace, timeout, network=False, extra_env=None):
    """Run a shell command (kind 'shell') or Python code (kind 'python') in the VM."""
    exe = cli()
    vm = await _ensure(workspace, network)
    argv = [exe, "exec"] + (["-i"] if kind == "python" else []) + ["-w", "/workspace"]
    env_dir = None
    if extra_env:
        env_dir = tempfile.mkdtemp(prefix="laios-env-")
        env_file = Path(env_dir) / "env"
        fd = os.open(env_file, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "w") as f:
            for k, v in extra_env.items():
                f.write(f"{k}={str(v).replace(chr(10), ' ')}\n")
        argv += ["--env-file", str(env_file)]
    argv += [vm["name"]] + (["python3", "-I", "-"] if kind == "python" else ["/bin/sh", "-c", payload])
    try:
        code, text = await run(argv, stdin=payload if kind == "python" else None, timeout=timeout)
    except asyncio.TimeoutError:
        await stop(vm["key"])                     # kill whatever hung by removing the VM
        raise
    finally:
        if env_dir:
            shutil.rmtree(env_dir, ignore_errors=True)
        vm["used"] = time.monotonic()
    return code, text


async def stop(key):
    vm = _vms.pop(key, None)
    if vm and cli():
        with contextlib.suppress(Exception):
            await run([cli(), "delete", "--force", vm["name"]], timeout=30)


async def stop_workspace(workspace):
    for net in (False, True):
        await stop(key_for(workspace, net))


async def stop_all():
    for key in list(_vms):
        await stop(key)


async def reap():
    now = time.monotonic()
    for key, vm in list(_vms.items()):
        if now - vm["used"] > IDLE_SECONDS:
            await stop(key)


# ---- API ------------------------------------------------------------------------------------

from fastapi import APIRouter, Depends, HTTPException, Request  # noqa: E402
from pydantic import BaseModel, ConfigDict, Field  # noqa: E402


def _authorize(request: Request):
    from app.services.model_operations import authorize
    return authorize(request)


router = APIRouter(prefix="/api/v1/sandbox", tags=["sandbox"], dependencies=[Depends(_authorize)])
_jobs = set()


def _admin(request: Request):
    if (getattr(request.state, "principal", None) or {}).get("role", "admin") != "admin":
        raise HTTPException(403, "Only an admin can change the Linux sandbox")


@router.get("")
async def get_sandbox(fresh: bool = False):
    return await status(fresh)


class SandboxBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    mode: str | None = Field(default=None, pattern=r"^(off|auto|on)$")
    image: str | None = Field(default=None, max_length=200, pattern=r"^[a-z0-9][a-z0-9._/:@-]{2,199}$")
    cpus: int | None = Field(default=None, ge=1, le=16)
    memory: str | None = Field(default=None, pattern=r"^\d{1,3}(M|G)$")


@router.put("/settings")
async def put_settings(body: SandboxBody, request: Request):
    _admin(request)
    s = settings()
    s.update({k: v for k, v in body.model_dump().items() if v is not None})
    save_settings(s)
    _status_cache["at"] = 0
    from app.services import audit_log
    audit_log.record("sandbox.settings", {k: v for k, v in body.model_dump().items() if v is not None})
    return await status(True)


@router.post("/prepare")
async def post_prepare(request: Request):
    _admin(request)
    job = asyncio.create_task(prepare() if cli() else install_tool())
    _jobs.add(job)
    job.add_done_callback(_jobs.discard)
    await asyncio.sleep(0.05)
    return await status()


TRY_COMMAND = ("echo \"== System ==\"; uname -sr; . /etc/os-release && echo \"$PRETTY_NAME\"; "
               "echo; echo \"== Inside the VM ==\"; echo \"CPUs: $(nproc)\"; "
               "awk '/MemTotal/ {print \"Memory: \" int($2 / 1024) \" MB\"}' /proc/meminfo; python3 --version; "
               "echo \"User: $(id -un)\"; echo; echo \"== Shared folder /workspace (only this) ==\"; ls -la /workspace; "
               "echo; echo \"== Your Mac's home folder is not here ==\"; ls /Users 2>&1 | head -3; "
               "echo; echo \"== Internet ==\"; (python3 -c \"import socket; socket.create_connection(('1.1.1.1', 443), 3)\" "
               "&& echo 'reachable') 2>/dev/null || echo 'blocked (offline network)'")


@router.post("/try")
async def post_try(request: Request):
    """Start a throwaway VM like an agent would (offline, an empty folder), show what
    is inside, then delete it. A fixed command: nothing from the request runs."""
    _admin(request)
    if not (await status(True))["image_ready"]:
        raise HTTPException(409, "Prepare the Linux sandbox first")
    folder = Path(tempfile.mkdtemp(prefix="laios-sandbox-try-", dir=TMP_DIR))
    (folder / "hello.txt").write_text("This file is in the folder the VM can see.\n")
    started = time.monotonic()
    try:
        vm = await _ensure(str(folder), False)
        vm["trial"] = True
        code, text = await execute("shell", TRY_COMMAND, str(folder), 60)
    except VmError as exc:
        raise HTTPException(409, str(exc)) from exc
    except asyncio.TimeoutError as exc:
        raise HTTPException(504, "The VM did not answer in 60 seconds") from exc
    finally:
        await stop_workspace(str(folder))
        shutil.rmtree(folder, ignore_errors=True)
    return {"ok": code == 0, "output": text[-6000:], "seconds": round(time.monotonic() - started, 1)}


@router.post("/stop")
async def post_stop(request: Request):
    _admin(request)
    await stop_all()
    return await status()
