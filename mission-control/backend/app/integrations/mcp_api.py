"""/api/v1/mcp - connect, test and remove MCP servers (admin only)."""
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict, Field

from app.integrations import mcp
from app.services import audit_log, vault
from app.services.model_operations import authorize

router = APIRouter(prefix="/api/v1/mcp", tags=["mcp"], dependencies=[Depends(authorize)])


class ServerBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str = Field(min_length=1, max_length=60)
    transport: str = Field(pattern="^(stdio|http)$")
    command: str | None = Field(default=None, max_length=2000)
    args: list[str] | None = None
    env: dict[str, str] = Field(default_factory=dict)
    secret_env: str | None = Field(default=None, max_length=64)
    url: str | None = Field(default=None, max_length=500)
    header: str | None = Field(default=None, max_length=60)
    secret: str | None = Field(default=None, max_length=8000)


class ServerUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    enabled: bool | None = None
    trusted: list[str] | None = None
    secret: str | None = Field(default=None, max_length=8000)


def store_secret(sid, value):
    name = mcp.secret_name(sid)
    vault.put_secret(name, value.strip())
    meta = vault.load_meta()
    entry = meta.get(name, {"created_at": vault.now()})
    entry.update(masked=vault.mask(value.strip()), updated_at=vault.now(),
                 description=f"MCP server token: {sid}")
    meta[name] = entry
    vault.save_meta(meta)


def view(s):
    return {**s, "has_secret": bool(vault.load_meta().get(mcp.secret_name(s["id"])))}


@router.get("")
async def list_servers():
    return {"servers": [view(s) for s in mcp.load()]}


@router.post("", status_code=201)
async def add_server(body: ServerBody):
    try:
        server = mcp.check(body.model_dump())
    except mcp.McpError as exc:
        raise HTTPException(422, str(exc))
    item = mcp.add(server)
    if (body.secret or "").strip():
        try:
            store_secret(item["id"], body.secret)
        except HTTPException:
            mcp.remove(item["id"])
            raise
    audit_log.record("mcp.add", {"id": item["id"], "transport": item["transport"]})
    test = await mcp.refresh(mcp.get(item["id"]))
    return {**view(mcp.get(item["id"])), "test": test}


@router.put("/{sid}")
async def change_server(sid: str, body: ServerUpdate):
    s = mcp.get(sid)
    if s is None:
        raise HTTPException(404, "MCP server not found")
    fields = {}
    if body.enabled is not None:
        fields["enabled"] = body.enabled
    if body.trusted is not None:
        known = {t["name"] for t in s.get("tools") or []}
        fields["trusted"] = sorted(set(body.trusted) & known)
    if (body.secret or "").strip():
        store_secret(sid, body.secret)
    audit_log.record("mcp.update", {"id": sid, **({"trusted": fields["trusted"]} if "trusted" in fields else {})})
    return view(mcp.update(sid, **fields) if fields else s)


@router.post("/{sid}/test")
async def test_server(sid: str):
    s = mcp.get(sid)
    if s is None:
        raise HTTPException(404, "MCP server not found")
    out = await mcp.refresh(s)
    return {**out, "server": view(mcp.get(sid))}


@router.delete("/{sid}")
async def remove_server(sid: str):
    if not mcp.remove(sid):
        raise HTTPException(404, "MCP server not found")
    name = mcp.secret_name(sid)
    try:
        vault.delete_secret(name)
    except HTTPException:
        pass
    meta = vault.load_meta()
    if meta.pop(name, None) is not None:
        vault.save_meta(meta)
    from app.integrations import mcp_oauth
    mcp_oauth.forget(sid)
    audit_log.record("mcp.remove", {"id": sid})
    return {"ok": True}
