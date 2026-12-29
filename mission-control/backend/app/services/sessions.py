"""Sign-in log: who signed in, from where, how long the session lasted.

Every password sign-in (DashX, Tailscale, LAN or this Mac) gets a session
id inside its signed cookie and a record in data/sign-ins.json (0600):
local user, the DashX SSO identity when the DashX broker sends one, the way
in, the client's address, browser, sign-in time, last activity and how it
ended (signed out, ended by an admin, expired). Failed sign-ins are kept
too, and an account is locked for LOCK_MINUTES after MAX_FAILS failures
(per account, not per address: many DashX users can share one address).
Records older than RETENTION_DAYS are removed.

The client address and X-DashX-User are believed only when the request
came through a trusted tunnel (127.0.0.1 or the saved connector IP), see
remote_access.as_remote; otherwise the connection's own address is used.
"""
import json
import os
import re
import secrets
import threading
import time
from datetime import datetime, timezone

from app.core.config import DATA_DIR

FILE = DATA_DIR / "sign-ins.json"
RETENTION_DAYS = 90
MAX_FAILS = 5
LOCK_MINUTES = 15
TOUCH_EVERY = 30      # seconds between last-activity updates
SAVE_EVERY = 60       # seconds between writes caused only by activity
MAX_RECORDS = 5000

DASHX_USER_RE = re.compile(r"^[A-Za-z0-9._%+@:\\/ -]{1,254}$")

_lock = threading.RLock()
_state = {"data": None, "dirty_at": 0.0, "saved_at": 0.0}


def _now():
    return time.time()


def iso(ts):
    return datetime.fromtimestamp(ts, timezone.utc).isoformat() if ts else None


def _load():
    if _state["data"] is None:
        try:
            raw = json.loads(FILE.read_text())
            data = {"sessions": raw.get("sessions") or {}, "failures": raw.get("failures") or []}
        except (OSError, ValueError, AttributeError):
            data = {"sessions": {}, "failures": []}
        _state["data"] = data
    return _state["data"]


def _prune(data, now):
    cutoff = now - RETENTION_DAYS * 86400
    data["sessions"] = {k: v for k, v in data["sessions"].items()
                        if (v.get("ended_at") or v.get("last_seen") or v.get("login_at") or 0) >= cutoff}
    data["failures"] = [f for f in data["failures"] if f.get("at", 0) >= cutoff][-MAX_RECORDS:]
    if len(data["sessions"]) > MAX_RECORDS:
        keep = sorted(data["sessions"].items(), key=lambda kv: kv[1].get("login_at", 0))[-MAX_RECORDS:]
        data["sessions"] = dict(keep)


def _save(force=True):
    data = _load()
    now = _now()
    if not force and now - _state["saved_at"] < SAVE_EVERY:
        _state["dirty_at"] = now
        return
    _prune(data, now)
    FILE.parent.mkdir(parents=True, exist_ok=True)
    tmp = FILE.with_suffix(".tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        json.dump(data, f, indent=1)
    os.replace(tmp, FILE)
    _state["saved_at"], _state["dirty_at"] = now, 0.0


def reset():
    """Tests."""
    with _lock:
        _state.update(data=None, dirty_at=0.0, saved_at=0.0)


def flush():
    with _lock:
        if _state["dirty_at"]:
            _save()


# ---- where a request came from ------------------------------------------------

def origin(request):
    """-> {"via", "host", "ip", "agent", "dashx_user", "dashx_mfa"} for a request.
    X-DashX-User / X-DashX-MFA come from the DashX broker, which strips any
    copy a visitor sends; they are read only for trusted tunnel requests."""
    from app.services import lan, remote_access
    headers = request.headers
    ip = request.client.host if request.client else ""
    proxied = headers.get(remote_access.MARKER) == "1"
    host = remote_access.display_host(headers) if proxied else (headers.get("host") or "")
    if proxied:
        via = ("DashX" if host.endswith(".dashxtech.com")
               else "Tailscale" if host.endswith(".ts.net") else "Tunnel")
    elif ip in lan.LOOPBACK:
        via = "This Mac"
    else:
        via = "LAN"
    dashx_user, dashx_mfa = None, None
    if proxied:
        # Only a trusted tunnel reaches this point (as_remote), and the DashX
        # broker replaces any copy a visitor sent.
        raw = (headers.get("x-dashx-user") or "").strip()
        if raw and DASHX_USER_RE.fullmatch(raw):
            dashx_user = raw
        mfa = (headers.get("x-dashx-mfa") or "").strip().lower()
        if mfa in ("true", "false"):
            dashx_mfa = mfa == "true"
    agent = " ".join((headers.get("user-agent") or "").split())[:300]
    return {"via": via, "host": host[:253], "ip": ip[:64], "agent": agent, "dashx_user": dashx_user,
            "dashx_mfa": dashx_mfa}


def is_remote(info):
    return info["via"] != "This Mac"


# ---- lockout -----------------------------------------------------------------

def locked_until(user, now=None):
    """Epoch seconds until which the account is locked, or 0."""
    now = now or _now()
    with _lock:
        data = _load()
        last_ok = max((s.get("login_at", 0) for s in data["sessions"].values() if s.get("user") == user), default=0)
        recent = [f["at"] for f in data["failures"]
                  if f.get("user") == user and f.get("at", 0) > max(last_ok, now - LOCK_MINUTES * 60)
                  and not f.get("cleared")]
    if len(recent) >= MAX_FAILS:
        until = max(recent) + LOCK_MINUTES * 60
        return until if until > now else 0
    return 0


def record_failure(user, info, reason="wrong password"):
    with _lock:
        data = _load()
        data["failures"].append({"user": user[:64], "at": _now(), "reason": reason, **info})
        _save()


def unlock(user):
    with _lock:
        data = _load()
        n = 0
        for f in data["failures"]:
            if f.get("user") == user and not f.get("cleared"):
                f["cleared"] = True
                n += 1
        _save()
    return n


# ---- sessions ------------------------------------------------------------------

def start(user, info, expires):
    sid = secrets.token_urlsafe(12)
    now = _now()
    with _lock:
        data = _load()
        data["sessions"][sid] = {"id": sid, "user": user, **info, "login_at": now,
                                 "last_seen": now, "expires_at": expires,
                                 "ended_at": None, "end_reason": None}
        _save()
    return sid


def active(sid):
    """False when the session was ended (signed out, ended by an admin)."""
    with _lock:
        s = _load()["sessions"].get(sid)
    if s is None:
        # unknown: removed by retention or the file was lost; the cookie's
        # own signature and expiry still apply
        return True
    return not s.get("ended_at")


def touch(sid):
    now = _now()
    with _lock:
        s = _load()["sessions"].get(sid)
        if s is None or s.get("ended_at") or now - s.get("last_seen", 0) < TOUCH_EVERY:
            return
        s["last_seen"] = now
        _save(force=False)


def end(sid, reason="signed out"):
    with _lock:
        s = _load()["sessions"].get(sid)
        if s is None or s.get("ended_at"):
            return None
        s["ended_at"], s["end_reason"] = _now(), reason
        _save()
        return dict(s)


def _view(s, now):
    out = dict(s)
    ended = s.get("ended_at")
    if not ended and s.get("expires_at") and s["expires_at"] < now:
        ended, out["end_reason"] = s["expires_at"], "expired"
    out["active"] = not ended
    out["duration_s"] = round((ended or now) - s.get("login_at", now))
    out["idle_s"] = None if ended else round(now - s.get("last_seen", now))
    for k in ("login_at", "last_seen", "expires_at"):
        out[k] = iso(s.get(k))
    out["ended_at"] = iso(ended)
    return out


def overview(limit=100):
    now = _now()
    with _lock:
        data = _load()
        rows = [_view(s, now) for s in data["sessions"].values()]
        fails = sorted(data["failures"], key=lambda f: f.get("at", 0), reverse=True)[:limit]
        users = {f.get("user") for f in data["failures"]}
    rows.sort(key=lambda r: r["login_at"] or "", reverse=True)
    locked = []
    for u in sorted(x for x in users if x):
        until = locked_until(u, now)
        if until:
            locked.append({"user": u, "until": iso(until), "minutes_left": max(1, round((until - now) / 60))})
    return {
        "active": [r for r in rows if r["active"]],
        "history": [r for r in rows if not r["active"]][:limit],
        "failures": [{**{k: v for k, v in f.items() if k != "at"}, "at": iso(f.get("at"))} for f in fails],
        "locked": locked,
        "retention_days": RETENTION_DAYS, "max_fails": MAX_FAILS, "lock_minutes": LOCK_MINUTES,
    }
