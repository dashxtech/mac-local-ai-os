"""171: /api/v1/system — version, startup service, databases, updates, config, readiness."""
import asyncio
import threading
import time
import uuid

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field

from app.services import audit_log, lifecycle
from app.services.model_operations import authorize
from app.system import config_io, database, launchagent, readiness, updates, version

router = APIRouter(prefix="/api/v1/system", tags=["system"], dependencies=[Depends(authorize)])
JOBS = {}


def job(kind, fn, *args):
    jid = uuid.uuid4().hex[:10]
    JOBS[jid] = {"id": jid, "kind": kind, "status": "running", "progress": "starting",
                 "started": time.time(), "finished": None, "result": None, "error": None}

    def run():
        j = JOBS[jid]
        try:
            j["result"] = fn(j, *args)
            j["status"] = "completed"
        except Exception as exc:  # noqa: BLE001
            j["status"], j["error"] = "failed", str(exc)[:600]
        finally:
            j["finished"] = time.time()
            audit_log.record(f"system.{kind}", {"ok": j["status"] == "completed", "error": j["error"]})
    threading.Thread(target=run, daemon=True, name=f"system-{kind}").start()
    for old in sorted(JOBS.values(), key=lambda x: x["started"])[:-20]:
        JOBS.pop(old["id"], None)
    return jid


def this_mac(request: Request, principal=Depends(authorize)):
    from app.services import lan
    if (request.client.host if request.client else "") not in lan.LOOPBACK or principal.get("role") != "admin":
        raise HTTPException(403, "Open the app on the Mac itself to do this")
    return principal


@router.get("/overview")
async def overview():
    u, svc = await asyncio.gather(asyncio.to_thread(updates.info), asyncio.to_thread(launchagent.status))
    return {"product": version.PRODUCT, "version": version.current(), "git": u, "service": svc,
            "can_restart": lifecycle.can_restart()}


@router.get("/jobs/{jid}")
async def get_job(jid: str):
    j = JOBS.get(jid)
    if not j:
        raise HTTPException(404, "No such job")
    return j


@router.post("/restart")
async def restart(_=Depends(this_mac)):
    if not lifecycle.can_restart():
        raise HTTPException(409, "Restart works only when the backend was started with run-backend.sh")
    audit_log.record("system.restart", {})
    asyncio.get_running_loop().call_later(0.5, lifecycle.request_restart)
    return {"restarting": True}


# ---- 171H databases ---------------------------------------------------------------------------

@router.get("/database")
async def db_status(check: bool = False):
    return await asyncio.to_thread(database.status, check)


@router.post("/database/snapshot", status_code=201)
async def db_snapshot():
    snap = await asyncio.to_thread(database.snapshot, "manual")
    if not snap:
        raise HTTPException(409, "No databases yet")
    audit_log.record("system.db_snapshot", {"databases": len(snap["databases"])})
    return snap


# ---- 171B startup service ---------------------------------------------------------------------

@router.get("/service")
async def service_status():
    return await asyncio.to_thread(launchagent.status)


class InstallBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    handover: bool = True


@router.post("/service/install")
async def service_install(body: InstallBody, _=Depends(this_mac)):
    try:
        s = await asyncio.to_thread(launchagent.install)
    except (RuntimeError, OSError) as exc:
        raise HTTPException(502, str(exc)) from exc
    audit_log.record("system.service_install", {"handover": body.handover})
    handing_over = body.handover and not launchagent.running_as_service() and lifecycle.can_stop()
    if handing_over:
        # this Terminal copy steps aside; the background service takes port 8090 within seconds
        asyncio.get_running_loop().call_later(1.0, lifecycle.request_stop)
    return {**s, "handing_over": handing_over}


@router.post("/service/uninstall")
async def service_uninstall(_=Depends(this_mac)):
    audit_log.record("system.service_uninstall", {})
    if launchagent.running_as_service():
        # removing the agent stops this very process: answer first
        threading.Timer(1.0, launchagent.uninstall).start()
        return {**launchagent.status(), "stopping": True}
    return {**await asyncio.to_thread(launchagent.uninstall), "stopping": False}


@router.post("/service/privacy")
async def service_privacy(_=Depends(this_mac)):
    await asyncio.to_thread(launchagent.open_privacy_settings)
    return {"opened": True}


# ---- 171I updates -----------------------------------------------------------------------------

@router.get("/updates")
async def updates_check():
    return await asyncio.to_thread(updates.check)


@router.post("/updates/apply", status_code=201)
async def updates_apply(_=Depends(this_mac)):
    if any(j["kind"] == "update" and j["status"] == "running" for j in JOBS.values()):
        raise HTTPException(409, "An update is already running")
    return {"job_id": job("update", updates.apply, lifecycle.request_restart)}


# ---- 171J configuration -----------------------------------------------------------------------

@router.get("/config/export")
async def config_export():
    doc = await asyncio.to_thread(config_io.export)
    audit_log.record("system.config_export", {"settings": len(doc["settings"]), "agents": len(doc["agents"]),
                                              "workflows": len(doc["workflows"])})
    name = f"mac-local-ai-os-config-{time.strftime('%Y%m%d')}.json"
    return JSONResponse(doc, headers={"Content-Disposition": f'attachment; filename="{name}"'})


class ImportBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    doc: dict
    selected: list[str] | None = Field(default=None, max_length=500)


@router.post("/config/preview")
async def config_preview(body: ImportBody):
    try:
        return await asyncio.to_thread(config_io.preview, body.doc)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc


@router.post("/config/import")
async def config_import(body: ImportBody, principal=Depends(authorize)):
    try:
        r = await asyncio.to_thread(config_io.apply, body.doc, body.selected, principal.get("user") or "admin")
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    audit_log.record("system.config_import", {"items": [f"{i['kind']}:{i['id']}" for i in r["applied"]][:50]})
    return {**r, "can_restart": lifecycle.can_restart()}


# ---- 171L/M readiness -------------------------------------------------------------------------

@router.get("/readiness")
async def readiness_view():
    from app.services.model_manager import runtime_status
    try:
        st = await asyncio.wait_for(runtime_status(), 6)
        splash_ok = bool(st.get("reachable")) if isinstance(st, dict) else False
    except Exception:  # noqa: BLE001
        splash_ok = False
    return await asyncio.to_thread(readiness.checks, splash_ok)


@router.post("/recovery-check", status_code=201)
async def recovery_check():
    if any(j["kind"] == "recovery" and j["status"] == "running" for j in JOBS.values()):
        raise HTTPException(409, "A recovery check is already running")
    return {"job_id": job("recovery", readiness.recovery_check)}


# ---- 172E: time zone used for "what time is it" answers ---------------------------

class TimezoneBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    timezone: str = Field(default="", max_length=64)


@router.get("/timezone")
async def get_timezone():
    from datetime import datetime
    from zoneinfo import available_timezones
    from app.services import clock
    tz, name = clock.user_zone()
    return {"timezone": clock.load().get("timezone") or "", "mac_zone": clock.mac_zone(),
            "effective": name, "now": datetime.now(tz).isoformat(timespec="minutes"),
            "zones": sorted(z for z in available_timezones()
                            if "/" in z and not z.startswith(("Etc/", "SystemV/", "posix/", "right/")))}


@router.put("/timezone")
async def put_timezone(body: TimezoneBody):
    from app.services import clock
    try:
        clock.save(body.timezone.strip())
    except Exception:
        raise HTTPException(422, "Unknown time zone")
    return await get_timezone()


# ---- module 29: data retention and resource limits ---------------------------------

class RetentionBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    conversations_days: int = Field(ge=0, le=3650)
    agent_runs_days: int = Field(ge=0, le=3650)
    workflow_runs_days: int = Field(ge=0, le=3650)
    notifications_days: int = Field(ge=0, le=3650)


class LimitsBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    agent_workers: int = Field(ge=1, le=8)


class DataSettingsBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    retention: RetentionBody
    limits: LimitsBody


@router.get("/data-settings")
async def get_data_settings():
    from app.system import retention
    s = retention.settings()
    preview = await asyncio.to_thread(retention.run, True, None, s)
    return {**s, "labels": retention.RETENTION, "would_remove": preview}


@router.put("/data-settings")
async def put_data_settings(body: DataSettingsBody, principal=Depends(authorize)):
    from app.system import retention
    if principal.get("role", "admin") != "admin":
        raise HTTPException(403, "Only an admin can change this")
    retention.save(body.model_dump())
    audit_log.record("system.data_settings", body.model_dump())
    return await get_data_settings()


@router.post("/cleanup")
async def cleanup_now():
    from app.system import retention
    removed = await asyncio.to_thread(retention.run)
    return {"removed": removed}


@router.get("/auto-reload")
def auto_reload_state():
    """Whether the service picks up code changes by itself, and what it did last."""
    from app.system import autoreload
    return {"enabled": autoreload.enabled(), **autoreload.STATE}
