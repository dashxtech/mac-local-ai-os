"""Run one command as administrator, through the macOS password window.

macOS shows its own dialog and checks the name and password; this app never
sees them. It also works from a Standard account: there the window asks for the
name and password of an administrator of this Mac.
"""
import re
import shutil
import subprocess
import tempfile
from pathlib import Path

from app.monitoring.services import me

OSASCRIPT = "/usr/bin/osascript"
SCRIPT = ["on run argv",
          'set cmd to ""',
          "repeat with i from 2 to count of argv",
          'set cmd to cmd & quoted form of (item i of argv) & " "',
          "end repeat",
          "do shell script cmd with prompt (item 1 of argv) with administrator privileges",
          "end run"]
WAIT = 300      # how long the password window may stay open


class AdminError(RuntimeError):
    pass


def available():
    return Path(OSASCRIPT).exists()


def run(argv, prompt):
    """Output of the command. AdminError says why it did not run."""
    if not available():
        raise AdminError("The administrator window works only on macOS")
    cmd = [OSASCRIPT] + [x for line in SCRIPT for x in ("-e", line)] + [prompt, *map(str, argv)]
    try:
        p = subprocess.run(cmd, capture_output=True, text=True, timeout=WAIT)
    except subprocess.TimeoutExpired:
        raise AdminError("Nobody answered the password window, so nothing was changed") from None
    except OSError as exc:
        raise AdminError(str(exc)) from None
    if p.returncode != 0:
        text = (p.stderr or p.stdout).strip()
        if "(-128)" in text:
            raise AdminError("You closed the password window, so nothing was changed")
        if "(-60007)" in text or "(-60005)" in text:
            raise AdminError("macOS did not accept the administrator name or password")
        text = re.sub(r"^.*?execution error:\s*|\s*\(-?\d+\)\s*$", "", text, flags=re.S)
        raise AdminError(text[-300:] or "The command failed")
    return p.stdout.strip()


def run_script(script, prompt):
    """Run one of the app's setup scripts for the current user.

    It runs from a private temporary copy: macOS may not let an administrator
    process read the app folder when that is inside Documents."""
    folder = Path(tempfile.mkdtemp(prefix="laios-setup-"))       # readable only by this user
    try:
        copy = folder / Path(script).name
        shutil.copyfile(script, copy)
        return run(["/bin/bash", copy, me()], prompt)
    finally:
        shutil.rmtree(folder, ignore_errors=True)
