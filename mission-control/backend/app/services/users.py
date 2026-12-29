"""164F/164G: user accounts, password login and roles.

On the Mac itself (loopback) the browser is signed in automatically as
the local administrator, like before. Other devices in the LAN must log
in with a user name and password (see app/services/lan.py).

Roles:
- admin:    everything.
- operator: use AI (chat, conversations, presets, benchmarks), read the
            rest. No vault, connections, policies, users or model changes.
- viewer:   read only dashboards and conversations; no chat.

Passwords: PBKDF2-HMAC-SHA256, 600k iterations, per user salt
(data/users.json, 0600). Sessions: signed cookie with user name,
expiry and a per user version (changing the password or role logs the
user out everywhere).
"""
import base64
import hashlib
import hmac
import json
import os
import re
import secrets
import time
from datetime import datetime, timezone
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field

from app.core.config import DATA_DIR

USERS_FILE = DATA_DIR / "users.json"
USER_COOKIE = "laios_user"
SESSION_HOURS = 12
ITERATIONS = 600_000
NAME_RE = re.compile(r"^[a-z0-9][a-z0-9_.-]{1,31}$")
ROLES = ("admin", "operator", "viewer")

# Paths only an admin may touch (any method).
ADMIN_ONLY = (
    "/api/v1/vault", "/api/v1/security", "/api/v1/users",
    "/api/v1/connections", "/api/v1/models/operations",
    "/api/v1/logs", "/api/v1/backups", "/api/v1/nodes",
    "/api/v1/system", "/api/v1/integrations", "/api/v1/mcp", "/api/v1/setup",
    "/api/v1/mac-control",
)
# Non-GET requests an operator may make.
OPERATOR_WRITE = (
    "/api/v1/ai/", "/api/v1/models/benchmarks", "/api/v1/agents/tasks",
)


def now():
    return datetime.now(timezone.utc).isoformat()


def load():
    try:
        data = json.loads(USERS_FILE.read_text())
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def save(users):
    USERS_FILE.parent.mkdir(parents=True, exist_ok=True)
    tmp = USERS_FILE.with_suffix(".tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        json.dump(users, f, indent=1)
    os.replace(tmp, USERS_FILE)


def hash_password(password, salt=None, iterations=None):
    salt = salt or secrets.token_bytes(16)
    n = iterations or ITERATIONS
    digest = hashlib.pbkdf2_hmac("sha256", password.encode(), salt, n)
    return "pbkdf2_sha256${}${}${}".format(
        n, base64.b64encode(salt).decode(), base64.b64encode(digest).decode())


def verify_password(password, stored):
    try:
        _, n, salt, digest = stored.split("$")
        expected = hash_password(password, base64.b64decode(salt), int(n))
    except (ValueError, AttributeError):
        return False
    return hmac.compare_digest(expected, stored)


# Constant-time answer for unknown users (no user enumeration by timing).
_DUMMY = None


def authenticate(username, password):
    global _DUMMY
    user = load().get(username)
    if not user or user.get("disabled"):
        if _DUMMY is None:
            _DUMMY = hash_password("x" * 12)
        verify_password(password, _DUMMY)
        return None
    if not verify_password(password, user["password"]):
        return None
    return user


def _key():
    from app.services.model_operations import admin_key
    return admin_key(create=True)


def _sign(payload):
    return hmac.new(_key().encode(), payload.encode(), hashlib.sha256).hexdigest()


def make_cookie(username, user, sid=None, expires=None):
    """Signed cookie: user, expiry, user version and (since the sign-in log)
    the session id, so one session can be ended on its own."""
    expires = expires or int(time.time()) + SESSION_HOURS * 3600
    payload = f"{username}|{expires}|{user.get('version', 1)}"
    if sid:
        payload += f"|{sid}"
    raw = f"{payload}|{_sign(payload)}"
    return base64.urlsafe_b64encode(raw.encode()).decode(), expires


def principal_from_cookie(value):
    """Cookie value -> {"user", "role"} or None."""
    if not value:
        return None
    try:
        raw = base64.urlsafe_b64decode(value.encode()).decode()
        parts = raw.split("|")
        if len(parts) == 5:
            username, expires, version, sid, signature = parts
        else:
            username, expires, version, signature = parts
            sid = None
        payload = "|".join(parts[:-1])
        if not hmac.compare_digest(signature, _sign(payload)):
            return None
        if int(expires) < time.time():
            return None
    except (ValueError, UnicodeDecodeError):
        return None
    user = load().get(username)
    if not user or user.get("disabled") or str(user.get("version", 1)) != version:
        return None
    if sid:
        from app.services import sessions
        if not sessions.active(sid):
            return None
        sessions.touch(sid)
    return {"user": username, "role": user["role"], "sid": sid}


def permitted(role, method, path):
    if role == "admin":
        return True
    if path.startswith(ADMIN_ONLY):
        return False
    if method in ("GET", "HEAD"):
        return True
    if role == "operator":
        return path.startswith(OPERATOR_WRITE)
    return False


def enforce(principal, request: Request):
    if not permitted(principal["role"], request.method, request.url.path):
        raise HTTPException(403, f"Role '{principal['role']}' may not do this")


# ---- login rate limiting (per client IP) ---------------------------------

FAILS = {}
MAX_FAILS = 20    # per address; the per-account lock (sessions.py) is the main guard
WINDOW = 300


def check_rate(ip):
    recent = [t for t in FAILS.get(ip, []) if t > time.time() - WINDOW]
    FAILS[ip] = recent
    if len(recent) >= MAX_FAILS:
        raise HTTPException(429, "Too many failed logins, try again later")


def note_failure(ip):
    FAILS.setdefault(ip, []).append(time.time())


# ---- user management API (admin) -----------------------------------------

def _authorize(request: Request):
    from app.services.model_operations import authorize
    return authorize(request)


router = APIRouter(prefix="/api/v1/users", tags=["users"],
                   dependencies=[Depends(_authorize)])


class NewUser(BaseModel):
    model_config = ConfigDict(extra="forbid")
    username: str = Field(min_length=2, max_length=32)
    password: str = Field(min_length=10, max_length=256)
    role: Literal["admin", "operator", "viewer"] = "operator"


class UserUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    password: str | None = Field(default=None, min_length=10, max_length=256)
    role: Literal["admin", "operator", "viewer"] | None = None
    disabled: bool | None = None


def public(name, u):
    return {"username": name, "role": u["role"],
            "disabled": bool(u.get("disabled")),
            "created_at": u.get("created_at"), "last_login": u.get("last_login")}


@router.get("")
async def list_users():
    return {"users": [public(k, v) for k, v in sorted(load().items())],
            "roles": list(ROLES)}


@router.post("", status_code=201)
async def create_user(body: NewUser):
    from app.services import audit_log
    name = body.username.lower()
    if not NAME_RE.match(name):
        raise HTTPException(422, "User name: 2-32 lowercase letters, digits, . _ -")
    users = load()
    if name in users:
        raise HTTPException(409, "User exists")
    users[name] = {"password": hash_password(body.password), "role": body.role,
                   "version": 1, "created_at": now()}
    save(users)
    audit_log.record("user.create", {"user": name, "role": body.role})
    return public(name, users[name])


@router.put("/{name}")
async def update_user(name: str, body: UserUpdate):
    from app.services import audit_log
    users = load()
    u = users.get(name)
    if u is None:
        raise HTTPException(404, "User not found")
    changed = []
    if body.password:
        u["password"] = hash_password(body.password)
        changed.append("password")
    if body.role and body.role != u["role"]:
        u["role"] = body.role
        changed.append("role")
    if body.disabled is not None and body.disabled != bool(u.get("disabled")):
        u["disabled"] = body.disabled
        changed.append("disabled")
    if changed:
        u["version"] = u.get("version", 1) + 1  # logs out existing sessions
        save(users)
        audit_log.record("user.update", {"user": name, "changed": changed,
                                         "role": u["role"]})
    return public(name, u)


@router.delete("/{name}", status_code=204)
async def delete_user(name: str):
    from app.services import audit_log
    users = load()
    if users.pop(name, None) is None:
        raise HTTPException(404, "User not found")
    save(users)
    audit_log.record("user.delete", {"user": name})
