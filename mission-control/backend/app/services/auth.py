"""Automatic browser login for the local UI.

The page served from 127.0.0.1 asks for a session once; the backend
answers only to a same-origin browser request on the loopback interface
(Host and Origin are checked, so other web sites cannot obtain it) and
sets an HttpOnly, SameSite=Strict cookie valid for 30 days. The admin key
in ~/.config/local-ai stays available for scripts (Authorization: Bearer).
"""
from fastapi import APIRouter, HTTPException, Request, Response
from pydantic import BaseModel, ConfigDict, Field

import time

from app.services import audit_log, sessions
from app.services import model_operations as ops

router = APIRouter(prefix="/api/v1/auth", tags=["auth"])


@router.post("/session")
async def create_session(request: Request, response: Response):
    ops.check_local(request)
    if ops._password_on_mac():
        raise HTTPException(403, "Remote access is set up, so this Mac also asks for your user name and password")

    origin = request.headers.get("origin")
    if not origin or origin not in ops.ALLOWED_ORIGINS:
        raise HTTPException(403, "Browser origin required")

    fetch_site = request.headers.get("sec-fetch-site")
    if fetch_site and fetch_site not in ("same-origin", "none"):
        raise HTTPException(403, "Cross-site request refused")

    key = ops.admin_key(create=True)
    value, expires = ops.make_session(key)

    response.set_cookie(
        ops.SESSION_COOKIE,
        value,
        max_age=ops.SESSION_DAYS * 86400,
        httponly=True,
        samesite="strict",
        secure=False,  # plain http on loopback; HTTPS comes in phase 10
        path="/",
    )
    audit_log.record("session.create", {"origin": origin})
    return {"authenticated": True, "expires": expires}


@router.get("/status")
async def status(request: Request):
    from app.services import lan
    client = request.client.host if request.client else ""
    local = client in lan.LOOPBACK
    password = local and ops._password_on_mac()
    try:
        principal = ops.authorize(request)
    except HTTPException:
        return {"authenticated": False, "local": local, "password_required": password}
    return {"authenticated": True, "local": local, "password_required": password,
            "user": principal["user"], "role": principal["role"]}


class LoginBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    username: str = Field(min_length=1, max_length=64)
    password: str = Field(min_length=1, max_length=256)


@router.post("/login")
async def login(body: LoginBody, request: Request, response: Response):
    """164F: password login (needed for access from other devices)."""
    import asyncio
    from datetime import datetime, timezone

    from app.services import lan, users

    ip = request.client.host if request.client else "?"
    if ip not in lan.LOOPBACK:
        _, error = lan.lan_principal(request.headers, request.url.scheme)
        if error:
            raise HTTPException(*error)
    users.check_rate(ip)
    name = body.username.strip().lower()
    info = sessions.origin(request)
    until = sessions.locked_until(name)
    if until:
        minutes = max(1, round((until - time.time()) / 60))
        sessions.record_failure(name, info, "account locked")
        audit_log.record("login.locked", {"user": name[:32], "ip": info["ip"], "via": info["via"]})
        raise HTTPException(429, f"Too many failed sign-ins for this account. Try again in {minutes} min, "
                                 "or ask an admin to unlock it (Settings > Network access).")
    user = await asyncio.to_thread(users.authenticate, name, body.password)
    if user is None:
        users.note_failure(ip)
        sessions.record_failure(name, info)
        audit_log.record("login.failure", {"user": name[:32], "ip": info["ip"], "via": info["via"],
                                           "dashx_user": info["dashx_user"]})
        if sessions.locked_until(name):
            audit_log.record("login.lockout", {"user": name[:32], "minutes": sessions.LOCK_MINUTES})
            if sessions.is_remote(info):
                _notify(f"Account {name[:32]} locked after {sessions.MAX_FAILS} failed sign-ins",
                        f"Last try from {info['ip']} via {info['via']}. It unlocks by itself in "
                        f"{sessions.LOCK_MINUTES} minutes.", "warning")
        raise HTTPException(401, "Wrong user name or password")

    all_users = users.load()
    all_users[name]["last_login"] = datetime.now(timezone.utc).isoformat()
    users.save(all_users)
    expires = int(time.time()) + users.SESSION_HOURS * 3600
    sid = sessions.start(name, info, expires)
    value, expires = users.make_cookie(name, user, sid, expires)
    response.set_cookie(
        users.USER_COOKIE, value,
        max_age=users.SESSION_HOURS * 3600,
        httponly=True, samesite="strict",
        secure=request.url.scheme == "https", path="/",
    )
    audit_log.record("login.success", {"user": name, "ip": info["ip"], "via": info["via"],
                                       "host": info["host"], "dashx_user": info["dashx_user"], "dashx_mfa": info["dashx_mfa"],
                                       "session": sid})
    if sessions.is_remote(info):
        who = name + (f" ({info['dashx_user']})" if info["dashx_user"] else "")
        _notify(f"Remote sign-in: {who}", f"Via {info['via']} from {info['ip']}"
                + (f" ({info['host']})" if info["host"] else "") + ".", "info")
    return {"authenticated": True, "user": name, "role": user["role"],
            "expires": expires}


@router.post("/logout")
async def logout(request: Request, response: Response):
    from app.services import users
    principal = users.principal_from_cookie(request.cookies.get(users.USER_COOKIE))
    if principal and principal.get("sid"):
        ended = sessions.end(principal["sid"], "signed out")
        if ended:
            audit_log.record("session.end", {"user": principal["user"], "session": principal["sid"],
                                             "reason": "signed out", "via": ended.get("via")})
    response.delete_cookie(users.USER_COOKIE, path="/")
    return {"authenticated": False}


def _notify(title, body, level):
    try:
        from app.workflows.notify import notify
        notify(title, body, level=level, source="security")
    except Exception:  # noqa: BLE001 - a failed notification must never block a sign-in
        pass
