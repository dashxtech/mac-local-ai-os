"""171L/171M: is this Mac ready for daily use? One list of plain checks, and the
final recovery check (make a fresh backup, then prove it restores)."""
import shutil
import time
from datetime import datetime, timezone

from app.core.config import BASE_DIR, DATA_DIR
from app.system import database, launchagent, version

DIST = BASE_DIR / "frontend" / "dist" / "index.html"
SRC = [BASE_DIR / "frontend" / "src", BASE_DIR / "frontend" / "index.html", BASE_DIR / "frontend" / "public"]


def _newest(path):
    if path.is_file():
        return path.stat().st_mtime
    newest = 0.0
    for p in path.rglob("*"):
        if p.is_file():
            newest = max(newest, p.stat().st_mtime)
    return newest


def ui_build():
    if not DIST.exists():
        return {"ok": False, "detail": "The UI is not built yet. It is built automatically when the backend starts."}
    src = max((_newest(p) for p in SRC if p.exists()), default=0)
    fresh = DIST.stat().st_mtime >= src
    return {"ok": fresh, "detail": "Built and up to date." if fresh
            else "The UI source changed after the last build. It is rebuilt at the next start."}


def last_backup():
    from app.monitoring import backups
    items = backups.list_backups()
    if not items:
        return None
    return items[0]


def checks(splash_ok):
    out = []

    def add(cid, title, ok, detail, level="required", action=None):
        out.append({"id": cid, "title": title, "ok": ok, "detail": detail, "level": level, "action": action})

    v = version.current()
    add("version", "Version", True, f"Mac Local AI OS {v}", "info")
    b = ui_build()
    add("ui", "App build", b["ok"], b["detail"])
    svc = launchagent.status()
    if not svc["supported"]:
        add("service", "Starts by itself after login", False, "Only on macOS.", "recommended")
    elif svc["needs_disk_access"]:
        add("service", "Starts by itself after login", False,
            "Installed, but macOS blocks it from reading the Documents folder. Allow Full Disk Access (Settings > Startup).",
            "recommended", "startup")
    else:
        add("service", "Starts by itself after login", svc["installed"],
            "Runs in the background, no Terminal needed." if svc["installed"] else "Not set up: the app runs only while Terminal is open.",
            "recommended", None if svc["installed"] else "startup")
    dbs = database.status(check=True)["databases"]
    bad = [d["name"] for d in dbs if d["ok"] is False]
    add("databases", "Databases healthy", not bad, f"{len(dbs)} databases pass the integrity check." if not bad
        else "Problem in: " + ", ".join(bad), "required", None if not bad else "database")
    lb = last_backup()
    if not lb:
        add("backup", "Recent backup", False, "No backup yet.", "required", "recovery")
        add("restore", "Backup restores correctly", False, "No backup to test yet.", "required", "recovery")
    else:
        created = datetime.fromisoformat(lb["created"].replace("Z", "+00:00"))
        age = (datetime.now(timezone.utc) - created).total_seconds() / 86400
        days = (datetime.now().date() - created.astimezone().date()).days      # calendar days, local time
        when = "today" if days <= 0 else "yesterday" if days == 1 else f"{days} days ago"
        add("backup", "Recent backup", age <= 7, f"Last backup {when}, at {created.astimezone().strftime('%H:%M')}.",
            "required", None if age <= 7 else "recovery")
        t = lb.get("last_test")
        add("restore", "Backup restores correctly", bool(t and t.get("ok")),
            ("Restore test passed: " + t["summary"]) if t and t.get("ok")
            else ("Restore test FAILED: " + t["summary"]) if t else "The newest backup was never test-restored.",
            "required", None if t and t.get("ok") else "recovery")
    from app.monitoring import backups
    encrypted = backups.settings().get("encrypt")
    add("encrypt", "Backups encrypted", bool(encrypted), "Backups are encrypted with your passphrase." if encrypted
        else "Backups are not encrypted. Turn it on in Backups if they leave this Mac.", "recommended")
    from app.services import lan
    ls = lan.settings()
    add("lan", "Access from other devices", True, "Off: only this Mac can open the app." if not ls["enabled"]
        else f"On, HTTPS only (port {ls['port']}), sign-in required.", "info")
    from app.services import users
    has_admin = any(u.get("role") == "admin" and not u.get("disabled") for u in users.load().values())
    if ls["enabled"]:
        add("users", "Admin account for other devices", has_admin, "Exists." if has_admin else "Create one on the Security page.", "required")
    from app.agents.tools import sandbox_available
    sb = sandbox_available()
    linux = _linux_sandbox()
    add("sandbox", "Agent sandbox", sb or linux, "Agent shell and Python tools run in the Linux sandbox (a small VM)." if linux
        else "Agent shell and Python tools run in the macOS sandbox." if sb
        else "macOS sandbox-exec not available: agent tools run without extra isolation.", "recommended")
    free = shutil.disk_usage(DATA_DIR if DATA_DIR.exists() else BASE_DIR).free / 2**30
    add("disk", "Free disk space", free >= 20, f"{free:.0f} GiB free.", "recommended")
    add("model", "Local model answers", splash_ok, "Splash is running." if splash_ok
        else "Splash is not reachable. Start it on the Services page.", "recommended")
    required = [c for c in out if c["level"] == "required"]
    return {"version": v, "checks": out, "ready": all(c["ok"] for c in required),
            "passed": sum(c["ok"] for c in out if c["level"] != "info"),
            "total": sum(1 for c in out if c["level"] != "info"), "checked_at": time.time()}


def _linux_sandbox():
    """The Linux VM sandbox is on and ready (from its last status check, no waiting)."""
    try:
        from app.agents import vm
        st = vm._status_cache.get("value") or {}
        return vm.settings()["mode"] != "off" and bool(st.get("installed") and st.get("service") and st.get("image_ready"))
    except Exception:  # noqa: BLE001
        return False


def recovery_check(state):
    """171L: make a fresh backup, then unpack and verify it in a temporary folder."""
    from app.monitoring import backups
    state["progress"] = "making a fresh backup"
    side = backups.create_backup(state, "recovery-check", verify=False)
    state["progress"] = "test-restoring it"
    result = backups.restore_test(state, side["name"])
    return {"backup": side["name"], **result}
