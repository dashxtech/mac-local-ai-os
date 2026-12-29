"""169J/K: backups with a GUI, schedule, retention, optional encryption,
external disks, export, verification and a full restore test.

A backup is one tar.gz (optionally AES-256 encrypted with openssl) plus a
small JSON sidecar used for listing. Inside the archive, manifest.json holds
the SHA-256 of every file, so a restore test can prove the copy is complete.
SQLite databases are copied with the online backup API, so copies are
consistent even while the app is running.
"""
import hashlib
import io
import json
import os
import shutil
import socket
import sqlite3
import subprocess
import tarfile
import tempfile
import threading
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path

import psutil

from app.core.config import APP_VERSION, BASE_DIR, CONFIG_DIR, DATA_DIR

SETTINGS_FILE = DATA_DIR / "backup-settings.json"
PASS_NAME = "backup-passphrase"
PREFIX = "local-ai-os-"
SKIP_DIRS = {"backups", "upgrade-backups", "config-import-backups", "__pycache__", "node_modules", ".venv", ".restore-staging", "logs",
             # programs and downloads the app can install again (Settings > Add-ons), not your data
             "tts-venv", "tts-removed", "downloads", "tmp-sums"}
SKIP_SUFFIX = ("-wal", "-shm", ".tmp", ".lock")
SECRET_NAMES = ("splash-api-key", "admin-key", "mission-control-admin-key")
SETS = {
    "data": "Mac Local AI OS data (chats, agents, knowledge, workflows, settings)",
    "config": "Model profiles and settings (~/.config/local-ai, without secrets unless encrypted)",
    "openwebui": "Open WebUI data",
}


def default_destination():
    root = BASE_DIR.parent / "backups"
    return str(root / "local-ai-os")


def settings():
    try:
        s = json.loads(SETTINGS_FILE.read_text())
    except (OSError, ValueError):
        s = {}
    return {"destination": s.get("destination") or default_destination(),
            "schedule": s.get("schedule", "0 3 * * *"),
            "timezone": s.get("timezone") or local_tz(),
            "enabled": bool(s.get("enabled", True)),
            "keep": int(s.get("keep", 14)),
            "encrypt": bool(s.get("encrypt", False)),
            "sets": [x for x in s.get("sets", ["data", "config", "openwebui"]) if x in SETS]}


def local_tz():
    try:
        link = os.readlink("/etc/localtime")
        return link.split("zoneinfo/")[-1]
    except OSError:
        return "UTC"


def save_settings(values):
    s = {**settings(), **values}
    dest = Path(s["destination"]).expanduser()
    if not dest.is_absolute():
        raise ValueError("Destination must be an absolute path")
    if dest.resolve() == DATA_DIR.resolve() or DATA_DIR.resolve() in dest.resolve().parents:
        raise ValueError("Destination cannot be inside the data folder it backs up")
    from app.workflows import cron
    if s["schedule"]:
        cron.validate(s["schedule"], s["timezone"])
    if not 1 <= int(s["keep"]) <= 365:
        raise ValueError("Keep between 1 and 365 backups")
    s["destination"] = str(dest)
    SETTINGS_FILE.parent.mkdir(parents=True, exist_ok=True)
    SETTINGS_FILE.write_text(json.dumps(s, indent=2))
    os.chmod(SETTINGS_FILE, 0o600)
    return settings()


# ---- passphrase -------------------------------------------------------------------

def passphrase(create=False):
    from app.services import vault
    p = vault.get_secret(PASS_NAME)
    if p or not create:
        return p
    import secrets
    p = secrets.token_urlsafe(24)
    vault.put_secret(PASS_NAME, p)
    meta = vault.load_meta()
    meta[PASS_NAME] = {"created_at": vault.now(), "updated_at": vault.now(), "masked": vault.mask(p),
                       "description": "Encrypts Mac Local AI OS backups. Keep a copy somewhere safe (password manager)."}
    vault.save_meta(meta)
    return p


# ---- collecting files ----------------------------------------------------------------

def set_roots():
    return {"data": DATA_DIR, "config": CONFIG_DIR, "openwebui": BASE_DIR.parent / "open-webui" / "data"}


def is_secret(rel):
    name = Path(rel).name
    return (name in SECRET_NAMES or "api-key" in name or name.endswith((".key", ".pem"))
            or rel.startswith("tls/") and not name.endswith(".crt"))


def walk(root, encrypt):
    root = Path(root)
    if not root.is_dir():
        return
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [d for d in dirnames if d not in SKIP_DIRS and not d.startswith(".restore")
                       and not d.endswith("-venv") and not (Path(dirpath) / d / "pyvenv.cfg").exists()]
        for fn in filenames:
            p = Path(dirpath) / fn
            rel = p.relative_to(root).as_posix()
            if fn.endswith(SKIP_SUFFIX) or fn == ".DS_Store" or p.is_symlink():
                continue
            if not encrypt and is_secret(rel):
                continue
            yield p, rel


def sqlite_copy(src, dst):
    s = sqlite3.connect(f"file:{src}?mode=ro", uri=True)
    d = sqlite3.connect(dst)
    try:
        s.backup(d)
    finally:
        d.close()
        s.close()


def is_sqlite(path):
    try:
        with open(path, "rb") as f:
            return f.read(16) == b"SQLite format 3\x00"
    except OSError:
        return False


def sha256(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


# ---- jobs -----------------------------------------------------------------------------

JOBS = {}
_lock = threading.Lock()


def job(kind, fn, *args):
    jid = uuid.uuid4().hex[:10]
    JOBS[jid] = {"id": jid, "kind": kind, "status": "running", "progress": "starting",
                 "started": time.time(), "finished": None, "result": None, "error": None}

    def runner():
        with _lock:
            try:
                JOBS[jid]["result"] = fn(JOBS[jid], *args)
                JOBS[jid]["status"] = "completed"
            except Exception as exc:  # noqa: BLE001
                JOBS[jid]["status"], JOBS[jid]["error"] = "failed", str(exc)[:500]
            finally:
                JOBS[jid]["finished"] = time.time()
                if NOTIFY:
                    j = JOBS[jid]
                    if j["status"] == "failed":
                        NOTIFY(f"Backup {kind} failed", j["error"], "critical")
                    elif kind == "restore-test":
                        r = j["result"] or {}
                        NOTIFY("Restore test passed" if r.get("ok") else "Restore test FAILED",
                               r.get("summary", ""), "info" if r.get("ok") else "critical")
    threading.Thread(target=runner, daemon=True).start()
    return jid


NOTIFY = None  # set by the monitor: notify(title, body, level)
AUDIT = None


def create_backup(state, reason="manual", verify=True):
    s = settings()
    dest = Path(s["destination"])
    dest.mkdir(parents=True, exist_ok=True)
    encrypt = s["encrypt"]
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    name = PREFIX + stamp
    archive = dest / (name + (".tar.gz.enc" if encrypt else ".tar.gz"))
    manifest = {"format": 1, "app_version": APP_VERSION, "host": socket.gethostname(),
                "created": datetime.now(timezone.utc).isoformat(), "reason": reason,
                "encrypted": encrypt, "sets": {}, "files": []}
    t0 = time.time()
    with tempfile.TemporaryDirectory(prefix="laios-backup-") as tmp:
        plain = Path(tmp) / "backup.tar.gz"
        with tarfile.open(plain, "w:gz", compresslevel=6) as tar:
            for set_id in s["sets"]:
                root = set_roots()[set_id]
                count = size = 0
                for p, rel in walk(root, encrypt):
                    state["progress"] = f"{set_id}: {rel}"
                    arc = f"{set_id}/{rel}"
                    src = p
                    if is_sqlite(p):
                        snap = Path(tmp) / ("db-" + uuid.uuid4().hex)
                        try:
                            sqlite_copy(p, snap)
                            src = snap
                        except sqlite3.Error:
                            src = p
                    try:
                        digest, n = sha256(src), src.stat().st_size
                        tar.add(src, arcname=arc, recursive=False)
                    except OSError:
                        continue  # file vanished or unreadable
                    finally:
                        if src != p:
                            src.unlink(missing_ok=True)
                    manifest["files"].append({"path": arc, "sha256": digest, "size": n})
                    count, size = count + 1, size + n
                manifest["sets"][set_id] = {"files": count, "bytes": size, "root": str(root)}
            raw = json.dumps(manifest, indent=1).encode()
            info = tarfile.TarInfo("manifest.json")
            info.size, info.mtime = len(raw), int(time.time())
            tar.addfile(info, io.BytesIO(raw))
        state["progress"] = "writing archive"
        if encrypt:
            encrypt_file(plain, archive, passphrase(create=True))
        else:
            shutil.copyfile(plain, archive)
    side = {"name": archive.name, "created": manifest["created"], "reason": reason, "encrypted": encrypt,
            "size_bytes": archive.stat().st_size, "sha256": sha256(archive), "sets": manifest["sets"],
            "files": len(manifest["files"]), "seconds": round(time.time() - t0, 1),
            "host": manifest["host"], "app_version": APP_VERSION, "last_test": None}
    sidecar(archive).write_text(json.dumps(side, indent=1))
    prune(dest, s["keep"])
    if verify:
        # every backup is test-restored right away (in a temporary folder), so a backup
        # is never "not tested" and a broken one is reported the same night
        state["progress"] = "test-restoring the new backup"
        side["last_test"] = restore_test(state, archive.name)
        if NOTIFY and not side["last_test"]["ok"]:
            NOTIFY("Restore test FAILED", side["last_test"].get("summary", ""), "critical")
    if AUDIT:
        AUDIT("backup.create", {"name": archive.name, "files": side["files"], "encrypted": encrypt, "reason": reason})
    return side


def sidecar(archive):
    return Path(str(archive) + ".json")


def encrypt_file(src, dst, pw):
    env = {**os.environ, "LAIOS_BACKUP_PASS": pw}
    p = subprocess.run(["openssl", "enc", "-aes-256-cbc", "-pbkdf2", "-iter", "200000", "-salt",
                        "-in", str(src), "-out", str(dst), "-pass", "env:LAIOS_BACKUP_PASS"],
                       env=env, capture_output=True, text=True, timeout=3600)
    if p.returncode != 0:
        raise RuntimeError("Encryption failed: " + p.stderr[-200:])


def decrypt_file(src, dst, pw):
    env = {**os.environ, "LAIOS_BACKUP_PASS": pw or ""}
    p = subprocess.run(["openssl", "enc", "-d", "-aes-256-cbc", "-pbkdf2", "-iter", "200000",
                        "-in", str(src), "-out", str(dst), "-pass", "env:LAIOS_BACKUP_PASS"],
                       env=env, capture_output=True, text=True, timeout=3600)
    if p.returncode != 0:
        raise RuntimeError("Cannot decrypt (wrong or missing passphrase)")


def list_backups(dest=None):
    dest = Path(dest or settings()["destination"])
    out = []
    try:
        files = sorted(dest.glob(PREFIX + "*.json"), reverse=True)
    except OSError:
        return out
    for f in files:
        try:
            side = json.loads(f.read_text())
        except (OSError, ValueError):
            continue
        archive = dest / side.get("name", "")
        side["present"] = archive.is_file()
        out.append(side)
    return out


def prune(dest, keep):
    items = list_backups(dest)
    for side in items[keep:]:
        archive = Path(dest) / side["name"]
        archive.unlink(missing_ok=True)
        sidecar(archive).unlink(missing_ok=True)


def resolve(name):
    dest = Path(settings()["destination"])
    if "/" in name or not name.startswith(PREFIX):
        raise KeyError(name)
    archive = dest / name
    if not archive.is_file():
        raise KeyError(name)
    return archive


def open_archive(archive, tmp):
    """Return a path to the plain tar.gz (decrypting into tmp when needed)."""
    if archive.name.endswith(".enc"):
        plain = Path(tmp) / "plain.tar.gz"
        decrypt_file(archive, plain, passphrase())
        return plain
    return archive


def safe_members(tar):
    for m in tar.getmembers():
        p = Path(m.name)
        if p.is_absolute() or ".." in p.parts or not (m.isfile() or m.isdir()):
            raise RuntimeError(f"Unsafe path in archive: {m.name}")
        yield m


def restore_test(state, name):
    """169K: unpack into a temp folder and prove every file is intact."""
    archive = resolve(name)
    side_path = sidecar(archive)
    side = json.loads(side_path.read_text()) if side_path.exists() else {}
    t0 = time.time()
    checks = []
    with tempfile.TemporaryDirectory(prefix="laios-restore-test-") as tmp:
        state["progress"] = "checking archive checksum"
        if side.get("sha256"):
            ok = sha256(archive) == side["sha256"]
            checks.append({"check": "Archive checksum", "ok": ok})
            if not ok:
                return finish_test(side_path, side, checks, t0)
        state["progress"] = "unpacking"
        plain = open_archive(archive, tmp)
        out = Path(tmp) / "x"
        with tarfile.open(plain, "r:gz") as tar:
            tar.extractall(out, members=list(safe_members(tar)), filter="data")
        manifest = json.loads((out / "manifest.json").read_text())
        bad = []
        for f in manifest["files"]:
            p = out / f["path"]
            if not p.is_file() or sha256(p) != f["sha256"]:
                bad.append(f["path"])
        checks.append({"check": f"{len(manifest['files'])} files match their checksums", "ok": not bad,
                       "detail": ", ".join(bad[:5])})
        dbs = [out / f["path"] for f in manifest["files"] if is_sqlite(out / f["path"])]
        broken = []
        for d in dbs:
            state["progress"] = f"integrity check {d.name}"
            try:
                c = sqlite3.connect(d)
                r = c.execute("PRAGMA integrity_check").fetchone()[0]
                c.close()
                if r != "ok":
                    broken.append(d.name)
            except sqlite3.Error:
                broken.append(d.name)
        checks.append({"check": f"{len(dbs)} databases pass integrity check", "ok": not broken,
                       "detail": ", ".join(broken)})
        bad_json = []
        for f in manifest["files"]:
            if f["path"].endswith(".json"):
                try:
                    json.loads((out / f["path"]).read_text())
                except (OSError, ValueError):
                    bad_json.append(f["path"])
        checks.append({"check": "Settings files are valid JSON", "ok": not bad_json, "detail": ", ".join(bad_json[:5])})
        checks.append({"check": "Contains Mac Local AI OS data", "ok": any(f["path"].startswith("data/") for f in manifest["files"])})
    return finish_test(side_path, side, checks, t0)


def finish_test(side_path, side, checks, t0):
    ok = all(c["ok"] for c in checks)
    result = {"ok": ok, "checks": checks, "seconds": round(time.time() - t0, 1),
              "tested_at": datetime.now(timezone.utc).isoformat(),
              "summary": f"{sum(c['ok'] for c in checks)}/{len(checks)} checks passed"}
    if side:
        side["last_test"] = result
        side_path.write_text(json.dumps(side, indent=1))
    if AUDIT:
        AUDIT("backup.restore_test", {"name": side.get("name"), "ok": ok})
    return result


# ---- restore (applied at the next start, before databases open) -----------------------

STAGING = DATA_DIR.parent / ".restore-staging"
MARKER = DATA_DIR.parent / ".restore-pending.json"


def stage_restore(state, name):
    archive = resolve(name)
    if STAGING.exists():
        shutil.rmtree(STAGING)
    STAGING.mkdir(parents=True)
    with tempfile.TemporaryDirectory(prefix="laios-restore-") as tmp:
        plain = open_archive(archive, tmp)
        with tarfile.open(plain, "r:gz") as tar:
            members = [m for m in safe_members(tar) if m.name.startswith("data/") or m.name == "manifest.json"]
            tar.extractall(STAGING, members=members, filter="data")
    MARKER.write_text(json.dumps({"name": name, "staged": time.time()}))
    if AUDIT:
        AUDIT("backup.restore", {"name": name})
    return {"staged": True, "name": name}


def apply_pending_restore():
    """Called at startup: swap the staged data folder in; keep the old one aside."""
    if not MARKER.exists() or not (STAGING / "data").is_dir():
        return None
    info = json.loads(MARKER.read_text())
    keep = DATA_DIR.parent / f"data.before-restore-{datetime.now().strftime('%Y%m%d-%H%M%S')}"
    if DATA_DIR.exists():
        DATA_DIR.rename(keep)
    (STAGING / "data").rename(DATA_DIR)
    os.chmod(DATA_DIR, 0o700)
    shutil.rmtree(STAGING, ignore_errors=True)
    MARKER.unlink(missing_ok=True)
    return {"restored": info.get("name"), "previous_data": str(keep)}


# ---- schedule / destinations ----------------------------------------------------------

def due(last_run, now=None):
    s = settings()
    if not s["enabled"] or not s["schedule"]:
        return False
    from app.workflows import cron
    now = now or datetime.now(timezone.utc)
    after = datetime.fromtimestamp(last_run, timezone.utc) if last_run else now.replace(second=0, microsecond=0)
    nxt = cron.next_time(s["schedule"], after, s["timezone"])
    return nxt <= now


def next_run():
    s = settings()
    if not s["enabled"] or not s["schedule"]:
        return None
    from app.workflows import cron
    return cron.next_time(s["schedule"], datetime.now(timezone.utc), s["timezone"]).isoformat()


def destinations():
    out = [{"path": default_destination(), "label": "This Mac (Mac Local AI OS folder)", "free_bytes": free(default_destination())}]
    for part in psutil.disk_partitions(all=False):
        mp = part.mountpoint
        if mp.startswith("/Volumes/") and os.access(mp, os.W_OK):
            out.append({"path": str(Path(mp) / "Local AI OS Backups"), "label": f"External disk: {Path(mp).name}",
                        "free_bytes": free(mp)})
    return out


def free(path):
    p = Path(path)
    while not p.exists() and p != p.parent:
        p = p.parent
    try:
        return shutil.disk_usage(p).free
    except OSError:
        return None
