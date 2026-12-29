"""171H: database safety.

Every store creates and upgrades its own tables when it opens (CREATE TABLE IF NOT
EXISTS, ALTER TABLE for new columns, PRAGMA user_version for conversations). This
module adds what a production upgrade needs around that:

* before the first start of a new app version, a consistent copy of every SQLite
  database is taken (sqlite backup API, safe while in WAL mode), so an upgrade can
  always be rolled back by hand;
* a status view: size, schema version, tables, integrity check;
* the last 5 pre-upgrade copies are kept.
"""
import json
import shutil
import sqlite3
import time
from pathlib import Path

from app.core.config import DATA_DIR
from app.system import version

STATE_FILE = DATA_DIR / "system-state.json"
SNAP_DIR = DATA_DIR / "upgrade-backups"
KEEP = 5

LABELS = {
    "conversations": "Ask AI conversations",
    "agents": "Agents, tasks and approvals",
    "workflows": "Workflows and runs",
    "knowledge": "Knowledge base",
    "telemetry": "Hardware history",
    "usage": "Usage and costs",
}


def state():
    try:
        return json.loads(STATE_FILE.read_text())
    except (OSError, ValueError):
        return {}


def save_state(s):
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    tmp = STATE_FILE.with_suffix(".tmp")
    tmp.write_text(json.dumps(s, indent=2))
    tmp.replace(STATE_FILE)


def databases():
    try:
        return sorted(p for p in DATA_DIR.glob("*.sqlite3") if p.is_file())
    except OSError:
        return []


def copy_db(src: Path, dst: Path):
    s = sqlite3.connect(f"file:{src}?mode=ro", uri=True, timeout=10)
    d = sqlite3.connect(dst)
    try:
        s.backup(d)
    finally:
        d.close()
        s.close()


def snapshot(reason):
    """Copies every database into upgrade-backups/<time>-<reason>/."""
    dbs = databases()
    if not dbs:
        return None
    stamp = time.strftime("%Y%m%d-%H%M%S")
    target = SNAP_DIR / f"{stamp}-{reason}"
    target.mkdir(parents=True, exist_ok=True)
    copied = []
    for db in dbs:
        try:
            copy_db(db, target / db.name)
            copied.append(db.name)
        except sqlite3.Error as exc:
            (target / (db.name + ".error.txt")).write_text(str(exc))
    sets = sorted((p for p in SNAP_DIR.iterdir() if p.is_dir()), key=lambda p: p.name)
    for old in sets[:-KEEP]:
        shutil.rmtree(old, ignore_errors=True)
    return {"folder": str(target), "databases": copied}


def on_startup():
    """Called by app.serve before any database opens."""
    s = state()
    now = version.current()
    before = s.get("version")
    if before != now:
        snap = snapshot(f"before-{now}") if before else None
        s.setdefault("upgrades", []).append({"from": before, "to": now, "at": time.time(),
                                             "backup": snap["folder"] if snap else None})
        s["upgrades"] = s["upgrades"][-20:]
        s["version"] = now
        save_state(s)
        return {"from": before, "to": now, "backup": snap}
    return None


def info(db: Path, check=False):
    out = {"file": db.name, "name": LABELS.get(db.stem, db.stem.replace("-", " ").capitalize()),
           "size_bytes": db.stat().st_size, "ok": None}
    for extra in ("-wal",):
        p = db.with_name(db.name + extra)
        if p.exists():
            out["size_bytes"] += p.stat().st_size
    try:
        c = sqlite3.connect(f"file:{db}?mode=ro", uri=True, timeout=5)
        try:
            out["schema_version"] = c.execute("PRAGMA user_version").fetchone()[0]
            out["tables"] = c.execute("SELECT COUNT(*) FROM sqlite_master WHERE type='table'").fetchone()[0]
            out["journal"] = c.execute("PRAGMA journal_mode").fetchone()[0]
            if check:
                r = c.execute("PRAGMA quick_check").fetchone()[0]
                out["ok"] = r == "ok"
                if r != "ok":
                    out["problem"] = r
        finally:
            c.close()
    except sqlite3.Error as exc:
        out["ok"] = False
        out["problem"] = str(exc)
    return out


def status(check=False):
    s = state()
    snaps = []
    if SNAP_DIR.exists():
        for p in sorted((p for p in SNAP_DIR.iterdir() if p.is_dir()), key=lambda p: p.name, reverse=True):
            size = sum(f.stat().st_size for f in p.glob("*.sqlite3"))
            snaps.append({"name": p.name, "size_bytes": size, "files": len(list(p.glob("*.sqlite3")))})
    return {"version": version.current(), "databases": [info(d, check) for d in databases()],
            "upgrades": list(reversed(s.get("upgrades", [])))[:10], "upgrade_backups": snaps,
            "checked_at": time.time() if check else None}
