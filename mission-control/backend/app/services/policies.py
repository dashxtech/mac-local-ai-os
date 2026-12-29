"""164H/164J: policy engine and privacy routing.

Policies (data/policies.json), checked by the gateway before any chat:

- local_only: nothing goes to cloud providers (CLIs, cloud connections).
- allow_sensitive_override: the user may confirm sending detected
  secrets to the cloud ("Send anyway"). Off = never.
- blocked_providers: provider ids that may not be used at all.
- audit_cloud_chats: write an audit event for every cloud request
  (provider, model, size; never the content).
"""
import json
import os

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict, Field

from app.core.config import DATA_DIR
from app.services import audit_log
from app.services.model_operations import authorize

router = APIRouter(
    prefix="/api/v1/security/policies",
    tags=["policies"],
    dependencies=[Depends(authorize)],
)

POLICIES_FILE = DATA_DIR / "policies.json"


class Policies(BaseModel):
    model_config = ConfigDict(extra="forbid")

    local_only: bool = False
    allow_sensitive_override: bool = True
    blocked_providers: list[str] = Field(default_factory=list, max_length=100)
    audit_cloud_chats: bool = True


def load():
    try:
        return Policies(**json.loads(POLICIES_FILE.read_text()))
    except (OSError, ValueError, TypeError):
        return Policies()


def save(p):
    POLICIES_FILE.parent.mkdir(parents=True, exist_ok=True)
    tmp = POLICIES_FILE.with_suffix(".tmp")
    tmp.write_text(p.model_dump_json(indent=1))
    os.chmod(tmp, 0o600)
    os.replace(tmp, POLICIES_FILE)


def allowed(provider_id, local, policies=None):
    """Can this provider be used at all? Returns (ok, reason)."""
    p = policies or load()
    if provider_id in p.blocked_providers:
        return False, "provider blocked by policy"
    if not local and p.local_only:
        return False, "local-only mode is on"
    return True, ""


def check_chat(provider_id, local, findings, allow_sensitive):
    """Raise HTTPException when a chat request breaks a policy."""
    p = load()
    ok, reason = allowed(provider_id, local, p)
    if not ok:
        raise HTTPException(403, f"Blocked: {reason}")
    if not local and findings:
        if not allow_sensitive:
            raise HTTPException(
                422,
                "Sensitive data detected (" + ", ".join(findings) + "). "
                "Use the local model or confirm sending it to the cloud.",
            )
        if not p.allow_sensitive_override:
            raise HTTPException(
                403, "Policy forbids sending sensitive data to the cloud")
    return p


@router.get("")
async def get_policies():
    return load()


@router.put("")
async def put_policies(body: Policies):
    before = load()
    save(body)
    changes = {k: v for k, v in body.model_dump().items()
               if getattr(before, k) != v}
    audit_log.record("policy.update", changes or {"unchanged": True})
    return body
