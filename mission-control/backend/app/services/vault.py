"""164C/164D: API Vault backed by the macOS Keychain.

Secrets are stored as generic passwords (service "local-ai-os") with the
`security` tool. The secret is written through `security -i` on stdin, so
it never appears in a process list. Only metadata (name, last 4 chars,
dates, which connections use it) is kept in data/vault.json.

On non-macOS systems (and in tests) LOCAL_AI_VAULT_DIR selects a file
store (one 0600 file per secret) instead.
"""
import json
import os
import re
import shlex
import shutil
import subprocess
from datetime import datetime, timezone
from pathlib import Path

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict, Field

from app.core.config import DATA_DIR
from app.services import audit_log
from app.services.model_operations import authorize

router = APIRouter(
    prefix="/api/v1/vault",
    tags=["vault"],
    dependencies=[Depends(authorize)],
)

SERVICE = "local-ai-os"
META_FILE = DATA_DIR / "vault.json"
NAME_RE = re.compile(r"^[a-z0-9][a-z0-9_.-]{0,63}$")
SECURITY = "/usr/bin/security"


def file_store():
    d = os.environ.get("LOCAL_AI_VAULT_DIR")
    if d:
        return Path(d)
    if not Path(SECURITY).exists():
        return DATA_DIR / "vault-files"
    return None


def now():
    return datetime.now(timezone.utc).isoformat()


def load_meta():
    try:
        return json.loads(META_FILE.read_text())
    except (OSError, ValueError):
        return {}


def save_meta(meta):
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    tmp = META_FILE.with_suffix(".tmp")
    tmp.write_text(json.dumps(meta, indent=1))
    os.chmod(tmp, 0o600)
    os.replace(tmp, META_FILE)


def _keychain(command):
    proc = subprocess.run(
        [SECURITY, "-i"], input=command + "\n", text=True,
        capture_output=True, timeout=20,
    )
    return proc


def put_secret(name, value):
    store = file_store()
    if store:
        store.mkdir(mode=0o700, parents=True, exist_ok=True)
        path = store / name
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w") as f:
            f.write(value)
        return
    cmd = (f"add-generic-password -U -s {SERVICE} -a {shlex.quote(name)} "
           f"-l {shlex.quote('Local AI OS: ' + name)} -w {shlex.quote(value)}")
    proc = _keychain(cmd)
    if proc.returncode != 0 or "error" in (proc.stderr or "").lower():
        raise HTTPException(500, "Keychain write failed")
    # Read back: catches quoting problems in `security -i`.
    if get_secret(name) != value:
        raise HTTPException(500, "Keychain write could not be verified")


def get_secret(name):
    if not NAME_RE.match(name or ""):
        return None
    store = file_store()
    if store:
        try:
            return (store / name).read_text()
        except OSError:
            return None
    proc = subprocess.run(
        [SECURITY, "find-generic-password", "-s", SERVICE, "-a", name, "-w"],
        capture_output=True, text=True, timeout=20,
    )
    if proc.returncode != 0:
        return None
    return proc.stdout.rstrip("\n")


def delete_secret(name):
    store = file_store()
    if store:
        (store / name).unlink(missing_ok=True)
        return
    subprocess.run(
        [SECURITY, "delete-generic-password", "-s", SERVICE, "-a", name],
        capture_output=True, timeout=20,
    )


def mask(value):
    return ("•" * 6 + value[-4:]) if len(value) >= 8 else "•" * 6


class SecretBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str
    value: str = Field(min_length=1, max_length=16_384)
    description: str = Field(default="", max_length=200)


@router.get("")
async def list_secrets():
    meta = load_meta()
    return {
        "backend": "file" if file_store() else "macos-keychain",
        "secrets": [{"name": k, **v} for k, v in sorted(meta.items())],
    }


@router.put("/{name}")
async def set_secret(name: str, body: SecretBody):
    if name != body.name or not NAME_RE.match(name):
        raise HTTPException(422, "Secret name: lowercase letters, digits, . _ -")
    value = body.value.strip()
    put_secret(name, value)
    meta = load_meta()
    entry = meta.get(name, {"created_at": now()})
    rotated = name in meta
    entry.update(masked=mask(value), updated_at=now(),
                 description=body.description)
    meta[name] = entry
    save_meta(meta)
    audit_log.record("vault.rotate" if rotated else "vault.create",
                     {"name": name})
    return {"name": name, **entry}


class AgentsBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    agents: list[str] = Field(default_factory=list, max_length=50)


@router.put("/{name}/agents")
async def share_with_agents(name: str, body: AgentsBody):
    """Let agents use this secret as an environment variable in their
    sandboxed commands. Such commands always wait for your OK."""
    meta = load_meta()
    if name not in meta:
        raise HTTPException(404, "Secret not found")
    if name.startswith(("app-", "mcp-", "notify-")):
        raise HTTPException(422, "This secret belongs to an app or MCP server and is used there only")
    agents = sorted({a for a in body.agents if re.fullmatch(r"[a-z0-9][a-z0-9_-]{0,39}", a)})
    meta[name]["agents"] = agents
    save_meta(meta)
    audit_log.record("vault.share_agents", {"name": name, "agents": agents})
    return {"name": name, **meta[name]}


@router.delete("/{name}", status_code=204)
async def remove_secret(name: str):
    meta = load_meta()
    if name not in meta:
        raise HTTPException(404, "Secret not found")
    from app.services.connections import connections_using
    users = connections_using(name)
    if users:
        raise HTTPException(409, "Secret is used by: " + ", ".join(users))
    delete_secret(name)
    meta.pop(name)
    save_meta(meta)
    audit_log.record("vault.delete", {"name": name})
