"""171B: run the backend as a macOS LaunchAgent, so Mac Local AI OS starts by itself
after you log in (also after a restart and FileVault unlock), without Terminal.

The agent runs scripts/run-backend.sh (which builds the UI when needed and starts
app.serve). Logs go to ~/Library/Logs/MacLocalAIOS/. Nothing needs sudo: it is a
per-user agent in ~/Library/LaunchAgents.
"""
import os
import plistlib
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path

from app.core.config import BASE_DIR

LABEL = "com.dashx.mac-local-ai-os"
AGENTS_DIR = Path(os.environ.get("LOCAL_AI_LAUNCH_AGENTS_DIR", Path.home() / "Library/LaunchAgents")).expanduser()
LOG_DIR = Path(os.environ.get("LOCAL_AI_SERVICE_LOG_DIR", Path.home() / "Library/Logs/MacLocalAIOS")).expanduser()
UNLOAD_WAIT = 30          # seconds for the running copy to finish
BOOTSTRAP_TRIES = 10
SCRIPT = BASE_DIR / "scripts" / "run-backend.sh"
PRIVACY_URL = "x-apple.systempreferences:com.apple.preference.security?Privacy_AllFiles"


def plist_path():
    return AGENTS_DIR / f"{LABEL}.plist"


def running_as_service():
    return os.environ.get("LOCAL_AI_SERVICE") == "1"


def _path_env():
    seen, out = set(), []
    for p in ["/opt/homebrew/bin", "/usr/local/bin", *os.environ.get("PATH", "").split(":"),
              "/usr/bin", "/bin", "/usr/sbin", "/sbin"]:
        if p and p not in seen and "/.venv/" not in p:
            seen.add(p)
            out.append(p)
    node = shutil.which("node")
    if node and str(Path(node).parent) not in seen:
        out.insert(0, str(Path(node).parent))
    return ":".join(out)


def _python():
    """The real Python program (outside ~/Documents, so launchd can start it)
    and the folders it needs on its path (this app + its packages)."""
    backend = BASE_DIR / "backend"
    venv_py = backend / ".venv" / "bin" / "python"
    exe = venv_py if venv_py.exists() else Path(sys.executable)
    try:
        real = exe.resolve()
    except OSError:
        real = exe
    ver = f"python{sys.version_info.major}.{sys.version_info.minor}"
    site = backend / ".venv" / "lib" / ver / "site-packages"
    paths = [str(backend)] + ([str(site)] if site.is_dir() else [])
    return str(real), ":".join(paths)


def build_plist():
    # Python runs directly (no shell script): only Python itself needs Full
    # Disk Access when the app lives in a protected folder such as Documents.
    exe, pythonpath = _python()
    return {
        "Label": LABEL,
        "ProgramArguments": [exe, "-m", "app.serve"],
        "WorkingDirectory": str(Path.home()),
        "EnvironmentVariables": {"LOCAL_AI_SERVICE": "1", "PATH": _path_env(), "LANG": "en_US.UTF-8",
                                 "PYTHONPATH": pythonpath, "PYTHONUNBUFFERED": "1"},
        "RunAtLoad": True,
        # restart after a crash, but not after a clean stop
        "KeepAlive": {"SuccessfulExit": False},
        "ThrottleInterval": 10,
        "ProcessType": "Interactive",
        "StandardOutPath": str(LOG_DIR / "backend.log"),
        "StandardErrorPath": str(LOG_DIR / "backend-error.log"),
    }


def _launchctl(*args, timeout=15):
    return subprocess.run(["launchctl", *args], capture_output=True, text=True, timeout=timeout)


def _domain():
    return f"gui/{os.getuid()}"


def loaded():
    """Returns launchctl's view of the agent or None."""
    if sys.platform != "darwin" or not shutil.which("launchctl"):
        return None
    r = _launchctl("print", f"{_domain()}/{LABEL}")
    if r.returncode != 0:
        return None
    text = r.stdout
    info = {"state": None, "pid": None, "last_exit": None}
    if m := re.search(r"^\s*state = (\S+)", text, re.M):
        info["state"] = m.group(1)
    if m := re.search(r"^\s*pid = (\d+)", text, re.M):
        info["pid"] = int(m.group(1))
    if m := re.search(r"last exit code = (-?\d+)", text):
        info["last_exit"] = int(m.group(1))
    return info


def _tail(path, n=60):
    try:
        with open(path, "rb") as f:
            f.seek(0, 2)
            size = f.tell()
            f.seek(max(0, size - 16000))
            return f.read().decode("utf-8", "replace").splitlines()[-n:]
    except OSError:
        return []


def needs_disk_access():
    """macOS blocks a background agent from reading ~/Documents until it is allowed."""
    lines = _tail(LOG_DIR / "backend-error.log", 40) + _tail(LOG_DIR / "backend.log", 20)
    return any("Operation not permitted" in ln for ln in lines)


def access_programs():
    """Programs to add under Privacy & Security > Full Disk Access."""
    return [_python()[0]]


def protected_folder():
    """True when the app lives where macOS asks before background apps read
    (Documents, Desktop, Downloads, iCloud Drive)."""
    home = Path.home()
    try:
        where = BASE_DIR.resolve()
    except OSError:
        where = BASE_DIR
    for d in ("Documents", "Desktop", "Downloads", "Library/Mobile Documents"):
        try:
            where.relative_to(home / d)
            return True
        except ValueError:
            continue
    return False


def status():
    p = plist_path()
    installed = p.exists()
    agent = loaded() if installed else None
    return {
        "supported": sys.platform == "darwin",
        "label": LABEL,
        "installed": installed,
        "loaded": agent is not None,
        "running": bool(agent and agent.get("pid")),
        "pid": agent.get("pid") if agent else None,
        "last_exit": agent.get("last_exit") if agent else None,
        "this_process_is_service": running_as_service(),
        "needs_disk_access": installed and needs_disk_access(),
        "access_programs": access_programs(),
        "protected_folder": protected_folder(),
        "plist": str(p),
        "logs": [str(LOG_DIR / "backend.log"), str(LOG_DIR / "backend-error.log")],
    }


def install():
    if sys.platform != "darwin":
        raise RuntimeError("Background start works only on macOS")
    LOG_DIR.mkdir(parents=True, exist_ok=True)
    AGENTS_DIR.mkdir(parents=True, exist_ok=True)
    p = plist_path()
    data = plistlib.dumps(build_plist())
    tmp = p.with_suffix(".tmp")
    tmp.write_bytes(data)
    tmp.replace(p)
    _launchctl("bootout", f"{_domain()}/{LABEL}")
    # bootout returns before the old copy has closed its work, and until it is gone launchd
    # refuses the new one with "Bootstrap failed: 5: Input/output error"
    for _ in range(UNLOAD_WAIT):
        if loaded() is None:
            break
        time.sleep(1)
    _launchctl("enable", f"{_domain()}/{LABEL}")
    for left in range(BOOTSTRAP_TRIES - 1, -1, -1):
        r = _launchctl("bootstrap", _domain(), str(p))
        if r.returncode == 0 or "already" in (r.stderr or "") or loaded() is not None:
            return status()
        if left:
            time.sleep(2)
    raise RuntimeError((r.stderr or r.stdout or "launchctl bootstrap failed").strip())


def uninstall():
    if sys.platform == "darwin":
        _launchctl("bootout", f"{_domain()}/{LABEL}")
    plist_path().unlink(missing_ok=True)
    return status()


def open_privacy_settings():
    subprocess.run(["open", PRIVACY_URL], check=False, timeout=10)
