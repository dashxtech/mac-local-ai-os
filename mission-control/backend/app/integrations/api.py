"""172B: /api/v1/integrations - connect, test and remove apps (admin)."""
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict, Field

from app.integrations import apps
from app.services import audit_log, vault
from app.services.model_operations import authorize

router = APIRouter(prefix="/api/v1/integrations", tags=["integrations"],
                   dependencies=[Depends(authorize)])


class AppBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    type: str = Field(pattern="^(" + "|".join(apps.CATALOG) + ")$")
    name: str = Field(min_length=1, max_length=60)
    config: dict[str, str] = Field(default_factory=dict)
    secret: str | None = Field(default=None, max_length=4000)


class AppUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str | None = Field(default=None, min_length=1, max_length=60)
    config: dict[str, str] | None = None
    secret: str | None = Field(default=None, max_length=4000)
    enabled: bool | None = None


def store_secret(app_id, kind, value):
    name = apps.secret_name(app_id)
    vault.put_secret(name, value.strip())
    meta = vault.load_meta()
    entry = meta.get(name, {"created_at": vault.now()})
    entry.update(masked=vault.mask(value.strip()), updated_at=vault.now(),
                 description=f"App integration: {apps.CATALOG[kind]['name']}")
    meta[name] = entry
    vault.save_meta(meta)


def view(a):
    return {**a, "type_name": apps.CATALOG[a["type"]]["name"],
            "has_secret": bool(vault.load_meta().get(apps.secret_name(a["id"])))}


@router.get("")
async def list_apps():
    return {"catalog": [{"type": k, **{f: v[f] for f in ("name", "category", "summary", "fields",
                                                          "secret", "secret_hint", "reads", "sends")}}
                        for k, v in apps.CATALOG.items()],
            "apps": [view(a) for a in apps.load()]}


@router.post("", status_code=201)
async def connect(body: AppBody):
    if not (body.secret or "").strip():
        raise HTTPException(422, apps.CATALOG[body.type]["secret"] + " is missing")
    try:
        config = apps.check_config(body.type, body.config, body.secret.strip())
    except apps.AppError as exc:
        raise HTTPException(422, str(exc))
    item = apps.add(body.type, body.name.strip(), config)
    try:
        store_secret(item["id"], body.type, body.secret)
    except HTTPException:
        apps.remove(item["id"])
        raise
    audit_log.record("integration.connect", {"id": item["id"], "type": body.type})
    return view(item)


@router.put("/{app_id}")
async def change(app_id: str, body: AppUpdate):
    a = apps.get(app_id)
    if a is None:
        raise HTTPException(404, "App not found")
    try:
        config = apps.check_config(a["type"], body.config if body.config is not None else a["config"],
                                   (body.secret or "").strip() or None)
    except apps.AppError as exc:
        raise HTTPException(422, str(exc))
    if body.secret and body.secret.strip():
        store_secret(app_id, a["type"], body.secret)
    fields = {"config": config}
    if body.name:
        fields["name"] = body.name.strip()
    if body.enabled is not None:
        fields["enabled"] = body.enabled
    audit_log.record("integration.update", {"id": app_id})
    return view(apps.update(app_id, **fields))


@router.post("/{app_id}/test")
async def test(app_id: str):
    a = apps.get(app_id)
    if a is None:
        raise HTTPException(404, "App not found")
    return await apps.test(a)


@router.delete("/{app_id}")
async def disconnect(app_id: str):
    if not apps.remove(app_id):
        raise HTTPException(404, "App not found")
    name = apps.secret_name(app_id)
    vault.delete_secret(name)
    meta = vault.load_meta()
    if meta.pop(name, None) is not None:
        vault.save_meta(meta)
    audit_log.record("integration.disconnect", {"id": app_id})
    return {"ok": True}
