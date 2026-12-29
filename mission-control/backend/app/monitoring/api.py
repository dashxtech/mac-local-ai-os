"""HTTP API for phase 8 (169): history, energy, alerts, services, logs,
backups and nodes."""
import asyncio
import os
import time
from pathlib import Path

import httpx
from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Query, Request
from fastapi.responses import FileResponse, PlainTextResponse
from pydantic import BaseModel, ConfigDict, Field

from app.core.config import BASE_DIR
from app.monitoring import alerts, backups, history, node_memory, nodes, services
from app.monitoring.metrics import CATALOG
from app.services import audit_log, lifecycle
from app.services.model_operations import authorize

auth = [Depends(authorize)]
POWER_SCRIPT = BASE_DIR / "scripts" / "install-power-readings.sh"


def _this_mac(request: Request, principal=Depends(authorize)):
    from app.system.api import this_mac
    return this_mac(request, principal)


def at_this_mac(request):
    """The password window opens on this Mac's screen, so only offer it to someone there."""
    try:
        _this_mac(request, getattr(request.state, "principal", None) or {})
        return True
    except HTTPException:
        return False


def _run_setup(script, prompt):
    from app.system import admin_prompt
    try:
        admin_prompt.run_script(script, prompt)
    except admin_prompt.AdminError as exc:
        raise HTTPException(409, str(exc)) from None


# ---- 169A-F: history ------------------------------------------------------------------

history_router = APIRouter(prefix="/api/v1/history", tags=["history"], dependencies=auth)


@history_router.get("/metrics")
async def catalog():
    return {"metrics": [{"id": k, "label": v[0], "unit": v[1], "group": v[2],
                         "latest": history.latest(k)} for k, v in CATALOG.items()],
            "ranges": list(history.RANGES)}


@history_router.get("")
async def series(metrics: str = Query(min_length=1, max_length=600),
                 range: str = Query(default="1h", pattern="^(" + "|".join(history.RANGES) + ")$")):  # noqa: A002
    names = [m for m in metrics.split(",") if m in CATALOG or m.startswith("svc_")][:12]
    if not names:
        raise HTTPException(422, "Unknown metrics")
    data = await asyncio.to_thread(history.query, names, history.RANGES[range])
    data["meta"] = {m: {"label": CATALOG.get(m, (m, "", ""))[0], "unit": CATALOG.get(m, ("", "", ""))[1]} for m in names}
    return data


@history_router.get("/energy")
async def energy(request: Request, days: int = Query(default=30, ge=1, le=365)):
    data = await asyncio.to_thread(history.energy, days)
    return {**data, "power_setup": power_setup(getattr(request.app.state, "native", None))}


def power_setup(native):
    """Command for the one-time setup of the power readings, or None when it is not needed:
    they work, or the first reading is still on its way."""
    if not native or native.has_data("powermetrics") or native.cache.get("powermetrics", {}).get("status") != "degraded":
        return None
    return f'sudo "{POWER_SCRIPT}"'


@history_router.get("/power-setup")
async def get_power_setup(request: Request):
    return {"command": power_setup(getattr(request.app.state, "native", None))}


@history_router.post("/power-setup")
async def run_power_setup(request: Request, _=Depends(_this_mac)):
    """The same setup without Terminal: macOS asks for an administrator password."""
    await asyncio.to_thread(_run_setup, POWER_SCRIPT,
                            "Mac Local AI OS wants to read how much power the chip uses. "
                            "This allows one read-only command, and nothing else.")
    audit_log.record("power.setup", {})
    native = getattr(request.app.state, "native", None)
    proc = native.processes.get("powermetrics") if native else None
    if proc:
        proc.terminate()        # its loop starts it again, now with readings
    return {"ok": True}


class HistorySettings(BaseModel):
    model_config = ConfigDict(extra="forbid")
    sample_seconds: int | None = Field(default=None, ge=5, le=300)
    retention_raw_hours: int | None = Field(default=None, ge=1, le=720)
    retention_1m_days: int | None = Field(default=None, ge=1, le=365)
    retention_15m_days: int | None = Field(default=None, ge=7, le=1095)
    retention_1h_days: int | None = Field(default=None, ge=30, le=3650)
    electricity_price_per_kwh: float | None = Field(default=None, ge=0, le=100)
    currency: str | None = Field(default=None, max_length=8)
    idle_overhead_w: float | None = Field(default=None, ge=0, le=1000)


@history_router.get("/settings")
async def get_history_settings():
    return history.settings()


@history_router.put("/settings")
async def put_history_settings(body: HistorySettings):
    return history.save_settings({k: v for k, v in body.model_dump().items() if v is not None})


# ---- 169I: alerts ------------------------------------------------------------------------

alerts_router = APIRouter(prefix="/api/v1/alerts", tags=["alerts"], dependencies=auth)


@alerts_router.get("")
async def list_alerts(active: bool = False):
    items = await asyncio.to_thread(alerts.list_alerts, active)
    return {"alerts": items, "active": sum(1 for a in items if a["ended"] is None)}


class Rule(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: str | None = Field(default=None, pattern=r"^[a-z0-9-]{1,40}$")
    name: str = Field(min_length=1, max_length=80)
    metric: str = Field(min_length=1, max_length=60)
    op: str = Field(pattern=r"^(>|>=|<|<=)$")
    threshold: float
    for_seconds: int = Field(default=60, ge=0, le=86400)
    level: str = Field(default="warning", pattern="^(info|warning|critical)$")
    enabled: bool = True


@alerts_router.get("/rules")
async def get_rules():
    return {"rules": alerts.rules(), "metrics": [{"id": k, "label": v[0], "unit": v[1]} for k, v in CATALOG.items()]
            + [{"id": f"svc_{s}_up", "label": f"{svc['name']} answers its health check (1 = yes)", "unit": ""} for s, svc in services.discover().items()]}


@alerts_router.put("/rules")
async def put_rules(body: list[Rule]):
    try:
        return {"rules": alerts.save_rules([r.model_dump() for r in body])}
    except ValueError as exc:
        raise HTTPException(422, str(exc))


@alerts_router.delete("/rules")
async def reset_rules():
    alerts.RULES_FILE.unlink(missing_ok=True)
    return {"rules": alerts.rules()}


@alerts_router.post("/{alert_id}/ack")
async def ack(alert_id: str):
    if not alerts.acknowledge(alert_id):
        raise HTTPException(404, "No such alert")
    return {"ok": True}


# ---- 169G: services --------------------------------------------------------------------

services_router = APIRouter(prefix="/api/v1/services", tags=["services"], dependencies=auth)


def _service_view(svc, request):
    st = services.launchd_state(svc)
    return {**svc, **st, "process": services.process_info(st["pid"]),
            "health": services.health.last.get(svc["id"]),
            "restarts_last_hour": len([t for t in services.health.restarts.get(svc["id"], []) if time.time() - t < 3600])}


@services_router.get("")
async def list_services(request: Request):
    svcs = await asyncio.to_thread(lambda: [_service_view(s, request) for s in services.discover().values()])
    native = request.app.state.native.snapshot() if getattr(request.app.state, "native", None) else {}
    collectors = [{"id": k, "status": v.get("status"), "age_seconds": v.get("age_seconds"), "error": v.get("error")}
                  for k, v in native.items()]
    me = services.process_info(os.getpid())
    return {"services": svcs, "collectors": collectors,
            "backend": {"pid": os.getpid(), **(me or {}), "can_restart": lifecycle.can_restart()},
            "control_ready": await asyncio.to_thread(services.control_ready)}


@services_router.get("/setup")
async def setup():
    return {"sudoers": services.sudoers_rule(), "command": services.setup_command()}


@services_router.post("/setup")
async def run_setup(_=Depends(_this_mac)):
    """The one-time setup without Terminal: macOS asks for an administrator password."""
    await asyncio.to_thread(_run_setup, services.SETUP_SCRIPT,
                            "Mac Local AI OS wants to start, stop and restart its services without asking each time.")
    audit_log.record("service.setup", {})
    return {"ok": True}


@services_router.post("/{sid}/{action}")
async def service_action(sid: str, action: str, request: Request):
    svc = services.discover().get(sid)
    if not svc:
        raise HTTPException(404, "Unknown service")
    if action not in ("start", "stop", "restart"):
        raise HTTPException(422, "Unknown action")
    try:
        out = await asyncio.to_thread(services.control, svc, action, at_this_mac(request))
    except PermissionError as exc:
        raise HTTPException(409, str(exc))
    except RuntimeError as exc:
        raise HTTPException(502, str(exc))
    audit_log.record("service." + action, {"service": sid})
    return {"ok": True, "output": out[-500:]}


class ServiceConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")
    health_url: str | None = Field(default=None, max_length=300)
    auto_restart: bool | None = None


@services_router.put("/{sid}")
async def configure_service(sid: str, body: ServiceConfig):
    if sid not in services.discover():
        raise HTTPException(404, "Unknown service")
    values = body.model_dump(exclude_none=True)
    if "health_url" in values and values["health_url"] and not services.is_local_url(values["health_url"]):
        raise HTTPException(422, "Health checks may only call this Mac or the LAN")
    audit_log.record("service.config", {"service": sid, **{k: v for k, v in values.items()}})
    return services.save_service_config(sid, values)


@services_router.post("/collectors/{name}/restart")
async def restart_collector(name: str, request: Request):
    native = getattr(request.app.state, "native", None)
    proc = native.processes.get(name) if native else None
    if not proc:
        raise HTTPException(404, "Collector not running")
    proc.terminate()  # its supervisor loop starts it again
    return {"ok": True}


@services_router.post("/backend/restart")
async def restart_backend(background: BackgroundTasks):
    if not lifecycle.can_restart():
        raise HTTPException(409, "Start the backend with scripts/run-backend.sh to allow restarts from the UI")
    audit_log.record("service.restart", {"service": "backend"})
    background.add_task(lifecycle.request_restart)
    return {"ok": True}


# ---- 169H: logs -------------------------------------------------------------------------

logs_router = APIRouter(prefix="/api/v1/logs", tags=["logs"], dependencies=auth)


@logs_router.get("")
async def log_sources():
    return {"sources": await asyncio.to_thread(services.log_sources)}


@logs_router.get("/{source_id}")
async def read_log(source_id: str, lines: int = Query(default=400, ge=10, le=5000),
                   q: str = Query(default="", max_length=200), level: str = Query(default="", pattern="^(|error|warning|info|debug)$"),
                   routine: bool = False):
    try:
        return await asyncio.to_thread(services.tail, source_id, lines, q, level, routine)
    except KeyError:
        raise HTTPException(404, "Unknown log")


# ---- 169J/K: backups ----------------------------------------------------------------------

backups_router = APIRouter(prefix="/api/v1/backups", tags=["backups"], dependencies=auth)


@backups_router.get("")
async def backups_overview():
    s = backups.settings()
    return {"settings": s, "backups": await asyncio.to_thread(backups.list_backups),
            "jobs": sorted(backups.JOBS.values(), key=lambda j: -j["started"])[:10],
            "next_run": backups.next_run(), "destinations": await asyncio.to_thread(backups.destinations),
            "sets": backups.SETS, "passphrase_set": bool(await asyncio.to_thread(backups.passphrase)),
            "restore_pending": backups.MARKER.exists(), "can_restart": lifecycle.can_restart()}


class BackupSettings(BaseModel):
    model_config = ConfigDict(extra="forbid")
    destination: str | None = Field(default=None, max_length=500)
    schedule: str | None = Field(default=None, max_length=100)
    timezone: str | None = Field(default=None, max_length=60)
    enabled: bool | None = None
    keep: int | None = Field(default=None, ge=1, le=365)
    encrypt: bool | None = None
    sets: list[str] | None = Field(default=None, max_length=5)


@backups_router.put("/settings")
async def put_backup_settings(body: BackupSettings):
    try:
        s = backups.save_settings(body.model_dump(exclude_none=True))
    except ValueError as exc:
        raise HTTPException(422, str(exc))
    if s["encrypt"]:
        await asyncio.to_thread(backups.passphrase, True)
    audit_log.record("backup.settings", {k: s[k] for k in ("destination", "schedule", "enabled", "keep", "encrypt")})
    return s


@backups_router.post("", status_code=201)
async def create_backup():
    return {"job_id": backups.job("create", backups.create_backup, "manual")}


@backups_router.get("/jobs/{jid}")
async def get_job(jid: str):
    j = backups.JOBS.get(jid)
    if not j:
        raise HTTPException(404, "No such job")
    return j


@backups_router.post("/{name}/test", status_code=201)
async def test_backup(name: str):
    try:
        backups.resolve(name)
    except KeyError:
        raise HTTPException(404, "No such backup")
    return {"job_id": backups.job("restore-test", backups.restore_test, name)}


@backups_router.post("/{name}/restore", status_code=201)
async def restore_backup(name: str):
    try:
        backups.resolve(name)
    except KeyError:
        raise HTTPException(404, "No such backup")

    def stage_and_restart(state, n):
        r = backups.stage_restore(state, n)
        r["restarting"] = lifecycle.request_restart()
        return r
    return {"job_id": backups.job("restore", stage_and_restart, name)}


@backups_router.get("/{name}/download")
async def download(name: str):
    try:
        path = backups.resolve(name)
    except KeyError:
        raise HTTPException(404, "No such backup")
    audit_log.record("backup.download", {"name": name})
    return FileResponse(path, filename=name, media_type="application/octet-stream")


@backups_router.delete("/{name}", status_code=204)
async def delete_backup(name: str):
    try:
        path = backups.resolve(name)
    except KeyError:
        raise HTTPException(404, "No such backup")
    path.unlink(missing_ok=True)
    backups.sidecar(path).unlink(missing_ok=True)
    audit_log.record("backup.delete", {"name": name})


# ---- 169L/M: nodes -----------------------------------------------------------------------

nodes_router = APIRouter(prefix="/api/v1/nodes", tags=["nodes"], dependencies=auth)
# Called by node agents: they authenticate with an enrollment code or their own token.
node_agent_router = APIRouter(prefix="/api/v1/node-agent", tags=["nodes"])
_attempts = []


@nodes_router.get("")
async def list_nodes():
    listed = [{**n, "memory": node_memory.public(n["id"])} for n in nodes.list_nodes()]
    return {"nodes": listed, "schedule": nodes.pick(), "agent_version": nodes.agent_version()}


@nodes_router.post("/enroll", status_code=201)
async def enroll():
    from app.services import lan
    code, expires, enroll_id = nodes.new_code()
    cfg = lan.settings()
    audit_log.record("node.enroll_code", {})
    return {"code": code, "expires": expires, "enroll_id": enroll_id,
            "servers": [f"https://{h}:{cfg['port']}" for h in await asyncio.to_thread(nodes.server_addresses)],
            "pin": await asyncio.to_thread(nodes.server_pin),
            "lan_ready": bool(cfg["enabled"] and lan.LISTENING["port"]),
            "install_url": "/api/v1/node-agent/install"}


class NodeModel(BaseModel):
    model_config = ConfigDict(extra="forbid")
    model: str = Field(min_length=1, max_length=200)


def _node_model(nid, model):
    node = nodes.load()["nodes"].get(nid)
    if not node:
        raise HTTPException(404, "No such node")
    url = node["info"].get("serve_url")
    if not url or node_memory.public(nid) is None:
        raise HTTPException(409, "Only Ollama on an online node can load models from here")
    if model not in node["info"].get("models", []):
        raise HTTPException(404, "The node does not have this model")
    return url


@nodes_router.post("/{nid}/load", status_code=202)
async def load_model(nid: str, body: NodeModel):
    url = _node_model(nid, body.model)
    try:
        node_memory.start_load(nid, url, body.model)
    except RuntimeError as exc:
        raise HTTPException(409, str(exc))
    nodes.set_keep(nid, body.model, True)
    return node_memory.public(nid)


@nodes_router.post("/{nid}/unload")
async def unload_model(nid: str, body: NodeModel):
    url = _node_model(nid, body.model)
    nodes.set_keep(nid, body.model, False)
    try:
        await node_memory.unload(nid, url, body.model)
    except (RuntimeError, httpx.HTTPError) as exc:
        raise HTTPException(502, f"Could not unload it: {exc or type(exc).__name__}")
    return node_memory.public(nid)


@nodes_router.get("/{nid}/reachable")
async def node_reachable(nid: str):
    try:
        return await asyncio.to_thread(nodes.reachable, nid)
    except KeyError:
        raise HTTPException(404, "No such node")


class NodeUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    enabled: bool | None = None
    name: str | None = Field(default=None, max_length=60)
    main_model: str | None = Field(default=None, max_length=200)
    kept_only: bool | None = None
    skip_thinking: bool | None = None


@nodes_router.put("/{nid}")
async def update_node(nid: str, body: NodeUpdate):
    try:
        return nodes.update(nid, body.enabled, body.name, body.main_model, body.kept_only,
                            body.skip_thinking)
    except KeyError:
        raise HTTPException(404, "No such node")
    except ValueError as exc:
        raise HTTPException(422, str(exc))


@nodes_router.delete("/{nid}", status_code=204)
async def delete_node(nid: str):
    try:
        nodes.remove(nid)
    except KeyError:
        raise HTTPException(404, "No such node")
    audit_log.record("node.delete", {"node": nid})


@nodes_router.get("/pick")
async def pick(model: str | None = Query(default=None, max_length=200)):
    return nodes.pick(model)


class Register(BaseModel):
    model_config = ConfigDict(extra="forbid")
    code: str = Field(min_length=6, max_length=40)
    name: str = Field(min_length=1, max_length=60)
    info: dict = Field(default_factory=dict)


@node_agent_router.post("/register", status_code=201)
async def register(body: Register, request: Request):
    now = time.time()
    _attempts[:] = [t for t in _attempts if now - t < 600]
    if len(_attempts) >= 20:
        raise HTTPException(429, "Too many attempts, wait a few minutes")
    _attempts.append(now)
    try:
        nid, token = nodes.register(
            body.code, body.name, body.info,
            request.headers.get("authorization", "").removeprefix("Bearer ").strip())
    except PermissionError as exc:
        audit_log.record("node.register_failed", {"ip": request.client.host if request.client else None})
        raise HTTPException(403, str(exc))
    audit_log.record("node.register", {"node": nid, "ip": request.client.host if request.client else None})
    return {"node_id": nid, "token": token, "interval": 15}


@node_agent_router.post("/heartbeat")
async def heartbeat(request: Request, later: BackgroundTasks):
    token = request.headers.get("authorization", "").removeprefix("Bearer ").strip()
    nid = nodes.authenticate(token)
    if not nid:
        raise HTTPException(401, "Unknown node token")
    try:
        info = await request.json()
    except ValueError:
        raise HTTPException(422, "JSON body expected")
    try:
        answer = nodes.heartbeat(nid, info)
        later.add_task(node_memory.heartbeat, nid, nodes.load()["nodes"][nid]["info"].get("serve_url"))
        return answer
    except KeyError:
        raise HTTPException(401, "Node removed")


AGENT_FILE = Path(__file__).resolve().parents[3] / "node-agent" / "local_ai_node.py"


@node_agent_router.get("/script")
async def agent_script():
    if not AGENT_FILE.is_file():
        raise HTTPException(404, "Agent script not found")
    return FileResponse(AGENT_FILE, filename="local_ai_node.py", media_type="text/x-python")


@node_agent_router.get("/install")
async def install_script():
    """Public like the agent itself: it holds the CA certificate, never a code or key."""
    try:
        text = await asyncio.to_thread(nodes.install_script)
    except OSError:
        raise HTTPException(404, "Turn on local network access in Settings > Network access first")
    return PlainTextResponse(text, headers={"Cache-Control": "no-store"})


ROUTERS = [history_router, alerts_router, services_router, logs_router, backups_router, nodes_router, node_agent_router]


@backups_router.post("/passphrase/reveal")
async def reveal_backup_passphrase(_=Depends(_this_mac)):
    """Show the backup password once, on the Mac itself, to an admin. Never logged."""
    from fastapi.responses import JSONResponse
    p = await asyncio.to_thread(backups.passphrase)
    if not p:
        raise HTTPException(404, "No backup password yet. Turn on encryption first.")
    audit_log.record("backup.passphrase_revealed", {})
    return JSONResponse({"passphrase": p, "keychain_service": "local-ai-os", "keychain_account": backups.PASS_NAME},
                        headers={"Cache-Control": "no-store"})
