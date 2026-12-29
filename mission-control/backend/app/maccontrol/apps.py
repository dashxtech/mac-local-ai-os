"""Short app names: "Chrome" means Google Chrome when no other app fits.

The helper finds apps only by their full name or identifier. When it finds none,
the typed words are compared with the installed and running apps. This only
resolves the name: guard.py then checks the identifier of the app that was found.
"""
import plistlib
import re
import subprocess
import unicodedata
from pathlib import Path

FOLDERS = ["/Applications", "/System/Applications", "/System/Applications/Utilities", "/Applications/Utilities",
           "~/Applications", "/System/Cryptexes/App/System/Applications", "/System/Library/CoreServices"]
RUNNING = re.compile(r"^(/.+?\.app)/Contents/MacOS/")
MAX_CHOICES = 8


def words(text):
    return re.findall(r"\w+", unicodedata.normalize("NFKC", str(text or "")).casefold())


def _running():
    """Apps started from somewhere else than the usual folders."""
    try:
        out = subprocess.run(["/bin/ps", "-axo", "comm="], capture_output=True, text=True, timeout=5).stdout
    except (OSError, subprocess.SubprocessError):
        return []
    found = {m.group(1) for m in map(RUNNING.match, out.splitlines()) if m}
    return [Path(p) for p in sorted(found) if not p.startswith(("/System/", "/Library/", "/usr/"))]


def _paths():
    folders = [Path(f).expanduser() for f in FOLDERS]
    try:
        folders += [p for p in Path("/Applications").iterdir() if "." not in p.name and p.is_dir()]
    except OSError:
        pass
    out = []
    for folder in folders:
        try:
            out += sorted(p for p in folder.iterdir() if p.suffix == ".app")
        except OSError:
            continue
    return out + _running()


def installed():
    """[{"name", "bundle", "names"}], one per identifier. Background-only programs are left out."""
    out = {}
    for path in _paths():
        try:
            with open(path / "Contents" / "Info.plist", "rb") as f:
                info = plistlib.load(f)
        except (OSError, ValueError, plistlib.InvalidFileException):
            continue
        bundle = info.get("CFBundleIdentifier")
        if not isinstance(bundle, str) or not bundle or info.get("LSBackgroundOnly") or info.get("LSUIElement"):
            continue
        names = [path.stem, info.get("CFBundleDisplayName"), info.get("CFBundleName")]
        out.setdefault(bundle, {"name": path.stem, "bundle": bundle, "names": [n for n in names if isinstance(n, str)]})
    return list(out.values())


def fitting(name):
    """Every app with the typed words, in this order, in one of its names."""
    wanted = words(name)
    if len("".join(wanted)) < 2:
        return []

    def fits(full):
        have = words(full)
        return any(have[i:i + len(wanted)] == wanted for i in range(len(have) - len(wanted) + 1))
    return [a for a in installed() if any(fits(n) for n in a["names"])]
