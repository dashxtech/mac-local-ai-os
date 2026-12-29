"""171I: install and update manager.

Mac Local AI OS is installed as a git checkout (see scripts/install.sh). An update
is `git pull --ff-only` from the repository it was installed from, followed by
the steps the changed files need (Python packages, UI packages, UI build) and a
restart. Before the restart, app.serve takes a copy of every database (171H).
Local edits are never overwritten: the update stops if files were changed here.
"""
import os
import subprocess
import time
from pathlib import Path

from app.core.config import BASE_DIR
from app.system import version

ROOT = BASE_DIR.parent          # git top level (local-ai/)
BACKEND = BASE_DIR / "backend"
FRONTEND = BASE_DIR / "frontend"
JOBS = {}


def git(*args, timeout=30):
    return subprocess.run(["git", "-C", str(ROOT), *args], capture_output=True, text=True, timeout=timeout,
                          env={**os.environ, "GIT_TERMINAL_PROMPT": "0"})


def _out(*args, timeout=30):
    r = git(*args, timeout=timeout)
    return r.stdout.strip() if r.returncode == 0 else None


def info():
    if not (ROOT / ".git").exists():
        return {"version": version.current(), "git": False}
    upstream = _out("rev-parse", "--abbrev-ref", "--symbolic-full-name", "@{u}")
    remote_url = None
    if upstream:
        remote_url = _out("remote", "get-url", upstream.split("/")[0])
    dirty = [ln for ln in (_out("status", "--porcelain", "--untracked-files=no") or "").splitlines() if ln]
    last = _out("log", "-1", "--format=%h%x1f%s%x1f%ct")
    commit = None
    if last:
        h, s, t = last.split("\x1f")
        commit = {"hash": h, "subject": s, "time": int(t)}
    return {"version": version.current(), "git": True, "branch": _out("rev-parse", "--abbrev-ref", "HEAD"),
            "commit": commit, "upstream": upstream, "remote": _safe_url(remote_url), "changed_files": len(dirty)}


def _safe_url(url):
    """Never show credentials that may be embedded in a remote URL."""
    if not url:
        return url
    if "@" in url and "://" in url:
        scheme, rest = url.split("://", 1)
        return scheme + "://" + rest.split("@", 1)[1]
    return url


def check():
    i = info()
    if not i.get("git"):
        return {**i, "available": False, "message": "This copy was not installed with git, so it cannot update itself."}
    if not i.get("upstream"):
        return {**i, "available": False, "message": "Not connected to an online repository yet. Updates appear here once it is published."}
    r = git("fetch", "--quiet", timeout=60)
    if r.returncode != 0:
        return {**i, "available": False, "message": "Could not reach the repository: " + (r.stderr.strip().splitlines() or ["unknown error"])[-1]}
    behind = int(_out("rev-list", "--count", "HEAD..@{u}") or 0)
    ahead = int(_out("rev-list", "--count", "@{u}..HEAD") or 0)
    log = (_out("log", "--format=%h%x1f%s", "HEAD..@{u}", "-30") or "").splitlines()
    changes = [dict(zip(("hash", "subject"), ln.split("\x1f", 1))) for ln in log if ln]
    remote_version = _out("show", "@{u}:mission-control/VERSION")
    return {**i, "available": behind > 0, "behind": behind, "ahead": ahead, "changes": changes,
            "new_version": remote_version, "checked_at": time.time(),
            "message": "Up to date." if not behind else f"{behind} update(s) available."}


def _run(state, label, cmd, cwd, timeout=900):
    state["progress"] = label
    r = subprocess.run(cmd, cwd=str(cwd), capture_output=True, text=True, timeout=timeout)
    state.setdefault("steps", []).append({"step": label, "ok": r.returncode == 0,
                                          "detail": (r.stderr or r.stdout).strip()[-400:] if r.returncode else ""})
    if r.returncode != 0:
        raise RuntimeError(f"{label} failed")


def pip_command():
    """Installs into the app's own environment (the service runs the Python outside it)."""
    from app.services import voice
    py, uv = voice.target_python(), voice._uv()
    start = [uv, "pip", "install", "--python", py] if uv else [py, "-m", "pip", "install"]
    return [*start, "-q", "-r", "requirements.lock"]


def apply(state, restart):
    i = info()
    if not i.get("upstream"):
        raise RuntimeError("Not connected to an online repository")
    if i.get("changed_files"):
        raise RuntimeError(f"{i['changed_files']} file(s) were changed on this Mac. Commit or undo them first, so the update cannot overwrite your work.")
    old = _out("rev-parse", "HEAD")
    state["progress"] = "downloading"
    r = git("pull", "--ff-only", "--quiet", timeout=180)
    state.setdefault("steps", []).append({"step": "Download update", "ok": r.returncode == 0, "detail": r.stderr.strip()[-400:]})
    if r.returncode != 0:
        raise RuntimeError("Download failed (the local copy has commits that are not online?)")
    new = _out("rev-parse", "HEAD")
    changed = (_out("diff", "--name-only", f"{old}..{new}") or "").splitlines()
    state["changed_files"] = len(changed)
    if any(p.startswith("mission-control/backend/requirements") for p in changed):
        _run(state, "Update Python packages", pip_command(), BACKEND)
    if any(p.startswith("mission-control/frontend/package") for p in changed):
        _run(state, "Update UI packages", ["npm", "ci", "--no-audit", "--no-fund", "--loglevel=error"], FRONTEND)
    if any(p.startswith("mission-control/frontend/") for p in changed):
        _run(state, "Build the UI", ["npm", "run", "build"], FRONTEND)
    state["progress"] = "restarting"
    state["restarting"] = restart()
    return {"from": old[:7] if old else None, "to": new[:7] if new else None, "version": version.current()}
