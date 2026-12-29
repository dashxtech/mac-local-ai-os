import asyncio
import hashlib
import hmac
import secrets
import time
import json
import os
import re
import stat
import uuid

from datetime import datetime, timezone
from pathlib import Path
from typing import Literal

from fastapi import APIRouter, HTTPException, Request, Depends
from pydantic import BaseModel

from app.services.model_manager import (
    inventory,
    runtime_status,
)

router = APIRouter(
    prefix="/api/v1/models/operations",
    tags=["model-operations"],
)

from app.core.config import CONFIG_DIR, DATA_DIR

BASE = CONFIG_DIR
KEY = BASE / "mission-control-admin-key"
MANAGER = Path.home() / ".local/bin/ai-model"
VERIFIER = BASE / "verify-model.py"

AUDIT_DIR = DATA_DIR

AUDIT = AUDIT_DIR / "model-operations.jsonl"

ALLOWED_ORIGINS = {
    "http://127.0.0.1:5173",
    "http://localhost:5173",
    "http://127.0.0.1:8090",
    "http://localhost:8090",
}

ALLOWED_HOSTS = {
    "127.0.0.1:5173",
    "localhost:5173",
    "127.0.0.1:8090",
    "localhost:8090",
}

operations = {}
operation_lock = asyncio.Lock()
active_task = None
shutting_down = False


def now():
    return datetime.now(timezone.utc).isoformat()


SESSION_COOKIE = "laios_session"
SESSION_DAYS = 30


def check_local(request: Request):
    if request.client is None or request.client.host not in {
        "127.0.0.1", "::1"
    }:
        raise HTTPException(403, "Local access required")

    if request.headers.get("host") not in ALLOWED_HOSTS:
        raise HTTPException(403, "Invalid host")

    origin = request.headers.get("origin")

    if origin and origin not in ALLOWED_ORIGINS:
        raise HTTPException(403, "Invalid origin")


def admin_key(create=False):
    """Read the admin key; with create=True make one on first run."""
    try:
        info = KEY.lstat()
    except FileNotFoundError:
        if not create:
            raise HTTPException(503, "Admin credential unavailable")
        KEY.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        fd = os.open(
            KEY, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600
        )
        with os.fdopen(fd, "w") as f:
            f.write(secrets.token_hex(48) + "\n")
        info = KEY.lstat()

    try:
        if (
            not stat.S_ISREG(info.st_mode)
            or info.st_uid != os.getuid()
            or stat.S_IMODE(info.st_mode) != 0o600
        ):
            raise ValueError("Invalid credential permissions")

        expected = KEY.read_text().strip()

        if len(expected) < 64:
            raise ValueError("Invalid credential")

    except (OSError, ValueError):
        raise HTTPException(503, "Admin credential unavailable")

    return expected


def session_signature(key, expires):
    return hmac.new(
        key.encode(), f"session:{expires}".encode(), hashlib.sha256
    ).hexdigest()


def make_session(key):
    expires = int(time.time()) + SESSION_DAYS * 86400
    return f"{expires}.{session_signature(key, expires)}", expires


def valid_session(key, value):
    try:
        expires_text, signature = (value or "").split(".", 1)
        expires = int(expires_text)
    except ValueError:
        return False

    if expires < time.time():
        return False

    return hmac.compare_digest(signature, session_signature(key, expires))


LOCAL_ADMIN = {"user": "local", "role": "admin", "local": True}


def _password_on_mac():
    from app.services import remote_access
    try:
        return remote_access.password_on_mac()["on"]
    except Exception:  # noqa: BLE001 - when unsure, ask for the password
        return True


def authorize(request: Request):
    """Returns the principal {"user", "role"}; raises 401/403.

    Loopback: admin key (Bearer) or the automatic browser session, as
    before. LAN (164K): HTTPS + known host + password login (164F),
    limited by role (164G).
    """
    from app.services import lan, users

    client = request.client.host if request.client else ""

    if client in lan.LOOPBACK:
        check_local(request)
        expected = admin_key()

        supplied = request.headers.get("authorization", "")

        if supplied and hmac.compare_digest(
            supplied.encode(),
            f"Bearer {expected}".encode(),
        ):
            principal = LOCAL_ADMIN
        # Browser session: HttpOnly, SameSite=Strict cookie issued by
        # /api/v1/auth/session to the Local AI OS page itself.
        elif (valid_session(expected, request.cookies.get(SESSION_COOKIE))
              and not _password_on_mac()):
            principal = LOCAL_ADMIN
        else:
            principal = users.principal_from_cookie(
                request.cookies.get(users.USER_COOKIE))
    else:
        principal, error = lan.lan_principal(
            request.headers, request.url.scheme)
        if error:
            raise HTTPException(*error)

    if principal is None:
        raise HTTPException(401, "Authorization required")

    users.enforce(principal, request)
    request.state.principal = principal
    return principal


class OperationRequest(BaseModel):
    action: Literal[
        "start", "stop", "restart", "switch", "verify"
    ]
    profile: str | None = None
    confirm: bool = False


def audit(record):
    AUDIT_DIR.mkdir(parents=True, exist_ok=True)

    fd = os.open(
        AUDIT,
        os.O_WRONLY | os.O_CREAT | os.O_APPEND | os.O_NOFOLLOW,
        0o600,
    )

    with os.fdopen(fd, "a") as f:
        f.write(json.dumps(record) + "\n")
        f.flush()
        os.fsync(f.fileno())


LOG_TAIL_BYTES = 6000


def redact(text):
    """Remove secrets from manager output before it is stored or shown."""
    try:
        key = (BASE / "splash-api-key").read_text().strip()
    except OSError:
        key = ""
    if len(key) >= 8:
        text = text.replace(key, "***")
    try:
        admin = KEY.read_text().strip()
        if len(admin) >= 8:
            text = text.replace(admin, "***")
    except OSError:
        pass
    text = re.sub(r"(?i)(bearer\s+)[A-Za-z0-9._~+/=-]{8,}", r"\1***", text)
    text = re.sub(r"(?i)(--api-key[ =]+)\S+", r"\1***", text)
    text = re.sub(r"\b(sk|hf)_[A-Za-z0-9]{16,}", "***", text)
    return text


async def failure_report(operation):
    """163K: what state the system is in after a failed operation."""
    try:
        info = await asyncio.to_thread(inventory)
        runtime = await runtime_status()
    except Exception as exc:  # noqa: BLE001
        return {"error": type(exc).__name__}

    configured = info.get("configured_profile")
    report = {
        "configured_profile": configured,
        "runtime_ready": bool(runtime.get("ready")),
        "runtime_reachable": bool(runtime.get("reachable")),
        "previous_profile": operation.get("previous_profile"),
    }
    if operation["action"] == "switch":
        report["rolled_back"] = (
            configured is not None and configured != operation.get("profile")
        )
    if report["runtime_ready"]:
        report["advice"] = (
            f"The system is running on profile '{configured}'. "
            "Check the log tail for why the new profile failed."
        )
    elif operation.get("previous_profile"):
        report["advice"] = (
            f"Runtime is not ready. Switch back to "
            f"'{operation['previous_profile']}' to recover."
        )
    else:
        report["advice"] = "Runtime is not ready. Try Start or Restart."
    return report


async def execute(operation, args):
    process = None
    tail = bytearray()

    try:
        operation["status"] = "running"
        operation["started_at"] = now()
        audit(operation)

        env = {
            "HOME": str(Path.home()),
            "PATH": "/opt/homebrew/bin:/usr/bin:/bin:/usr/sbin:/sbin",
            "AI_MODEL_NONINTERACTIVE": "1",
            "LANG": "en_US.UTF-8",
        }

        process = await asyncio.create_subprocess_exec(
            *args,
            env=env,
            stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.STDOUT,
            start_new_session=True,
        )

        # Consume output without exposing raw logs or secrets.
        while True:
            chunk = await process.stdout.read(4096)

            if not chunk:
                break

            tail.extend(chunk)
            del tail[:-LOG_TAIL_BYTES]
            operation["last_activity"] = now()

        code = await process.wait()

        operation["exit_code"] = code
        operation["status"] = (
            "completed" if code == 0 else "failed"
        )

        if code != 0:
            operation["log_tail"] = redact(
                tail.decode(errors="replace")
            )[-LOG_TAIL_BYTES:]
            operation["report"] = await failure_report(operation)

    except asyncio.CancelledError:
        operation["status"] = "interrupted"

        if process and process.returncode is None:
            process.terminate()
            await process.wait()

        raise

    except Exception as exc:
        operation["status"] = "failed"
        operation["error"] = type(exc).__name__

    finally:
        operation["finished_at"] = now()

        try:
            audit(operation)
        finally:
            operation_lock.release()


@router.post("", dependencies=[Depends(authorize)])
async def create_operation(body: OperationRequest):
    global active_task

    if shutting_down:
        raise HTTPException(503, "Backend is shutting down")

    if not body.confirm:
        raise HTTPException(400, "Confirmation required")

    if operation_lock.locked():
        raise HTTPException(409, "Operation already running")

    await operation_lock.acquire()

    try:
        info = await asyncio.to_thread(inventory)

        if shutting_down:
            raise HTTPException(503, "Backend is shutting down")


        if info["operation_locked"]:
            raise HTTPException(409, "CLI manager is locked")

        if body.action == "switch":
            profiles = {
                item["id"] for item in info["profiles"]
            }

            if (
                not body.profile
                or not re.fullmatch(
                    r"[a-zA-Z0-9_-]+", body.profile
                )
                or body.profile not in profiles
                or body.profile in {
                    "start", "stop", "restart", "verify",
                    "list", "current", "status", "logs",
                    "errors", "unlock", "help",
                }
            ):
                raise HTTPException(400, "Invalid model profile")

            args = [str(MANAGER), body.profile]

        elif body.profile is not None:
            raise HTTPException(400, "Unexpected profile")

        elif body.action == "verify":
            args = ["/usr/bin/python3", str(VERIFIER)]

        else:
            args = [str(MANAGER), body.action]

        if body.action in {"stop", "restart", "switch"}:
            runtime = await runtime_status()

            if not runtime.get("reachable"):
                raise HTTPException(
                    409,
                    "Runtime unavailable; use local CLI",
                )

            if runtime.get("active_requests") != 0:
                raise HTTPException(
                    409,
                    "Active requests or unknown request state",
                )

        operation = {
            "id": uuid.uuid4().hex,
            "action": body.action,
            "profile": body.profile,
            "previous_profile": info.get("configured_profile"),
            "status": "queued",
            "created_at": now(),
        }

        if shutting_down:
            raise HTTPException(503, "Backend is shutting down")

        audit(operation)

        operations[operation["id"]] = operation

        while len(operations) > 100:
            operations.pop(next(iter(operations)))

        active_task = asyncio.create_task(
            execute(operation, args)
        )

        return dict(operation)

    except BaseException:
        operation_lock.release()
        raise


@router.get("", dependencies=[Depends(authorize)])
async def list_operations():
    return {
        "busy": operation_lock.locked(),
        "operations": list(reversed(
            list(operations.values())
        )),
    }


@router.get(
    "/{operation_id}",
    dependencies=[Depends(authorize)],
)
async def get_operation(operation_id: str):
    if operation_id not in operations:
        raise HTTPException(404, "Operation not found")

    return operations[operation_id]


def restore_operation_history():
    global shutting_down

    shutting_down = False
    operations.clear()

    if not AUDIT.exists():
        return

    info = AUDIT.lstat()

    if (
        not stat.S_ISREG(info.st_mode)
        or info.st_uid != os.getuid()
        or stat.S_IMODE(info.st_mode) != 0o600
    ):
        raise RuntimeError("Invalid operation audit permissions")

    recovered = {}

    with AUDIT.open("r") as f:
        for line in f:
            try:
                record = json.loads(line)
            except json.JSONDecodeError:
                continue

            if not isinstance(record, dict):
                continue

            operation_id = record.get("id")

            if not isinstance(operation_id, str):
                continue

            if not re.fullmatch(r"[a-f0-9]{32}", operation_id):
                continue

            recovered[operation_id] = record

    for record in recovered.values():
        if record.get("status") in {"queued", "running"}:
            record["status"] = "recovery_required"
            record["recovered_at"] = now()
            audit(record)

    operations.update(
        list(recovered.items())[-100:]
    )


async def shutdown_operations():
    global shutting_down

    shutting_down = True

    # Wait for any accepted operation, including its rollback.
    # Do not cancel the manager subprocess on normal shutdown.
    await operation_lock.acquire()
    operation_lock.release()

    if active_task is not None:
        await asyncio.shield(active_task)
