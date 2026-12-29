"""167: Workflows API (/api/v1/workflows)."""
import re

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel, ConfigDict, Field

from app.services import audit_log
from app.services.model_operations import authorize
from app.workflows import cron, store
from app.workflows.engine import NODE_TYPES, engine, schedule_of, validate
from app.workflows.templates import TEMPLATES

router = APIRouter(prefix="/api/v1/workflows", tags=["workflows"],
                   dependencies=[Depends(authorize)])


def who(request):
    return (getattr(request.state, "principal", None) or {}).get("user", "local")


class WorkflowBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str = Field(min_length=1, max_length=80)
    description: str = Field(default="", max_length=2000)
    enabled: bool = True
    definition: dict
    note: str | None = Field(default=None, max_length=300)


def check(defn):
    if not isinstance(defn.get("nodes"), list) or not isinstance(defn.get("edges"), list):
        raise HTTPException(422, "definition needs nodes and edges lists")
    if len(defn["nodes"]) > 100 or len(defn["edges"]) > 300:
        raise HTTPException(422, "workflow too large")
    try:
        validate(defn)
    except ValueError as exc:
        raise HTTPException(422, str(exc))


def wf_view(w):
    last = store.q1("SELECT id, status, started_at, finished_at FROM runs WHERE workflow_id=? "
                    "ORDER BY started_at DESC LIMIT 1", (w["id"],))
    sched = schedule_of(w["definition"])
    return {**w, "schedule": sched[0] if sched else None,
            "timezone": sched[1] if sched else None, "last_run": last}


@router.get("")
async def list_workflows():
    items = [store.get_workflow(w["id"]) for w in store.q("SELECT id FROM workflows ORDER BY name")]
    return {"workflows": [wf_view(w) for w in items], "node_types": NODE_TYPES,
            "templates": [{k: t[k] for k in ("id", "name", "description")} for t in TEMPLATES]}


def save_version(wid, defn, by, note):
    w = store.q1("SELECT version FROM workflows WHERE id=?", (wid,))
    last = store.q1("SELECT MAX(version) AS v FROM versions WHERE workflow_id=?", (wid,))
    version = (last["v"] or 0) + 1 if last else 1
    store.insert("versions", {"workflow_id": wid, "version": version, "definition": defn,
                              "note": note, "created_by": by, "created_at": store.now()})
    if w:
        store.update("workflows", {"id": wid}, {"version": version, "updated_at": store.now()})
    return version


@router.post("", status_code=201)
async def create_workflow(body: WorkflowBody, request: Request):
    check(body.definition)
    base = re.sub(r"[^a-z0-9]+", "-", body.name.lower()).strip("-")[:40] or "workflow"
    wid, n = base, 2
    while store.q1("SELECT id FROM workflows WHERE id=?", (wid,)):
        wid, n = f"{base}-{n}", n + 1
    store.insert("workflows", {"id": wid, "name": body.name, "description": body.description,
                               "enabled": body.enabled, "version": 1,
                               "created_at": store.now(), "updated_at": store.now()})
    save_version(wid, body.definition, who(request), body.note or "created")
    engine.reschedule(wid)
    audit_log.record("workflow.create", {"workflow": wid, "by": who(request)})
    return wf_view(store.get_workflow(wid))


class FromTemplate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    template: str = Field(max_length=60)
    name: str | None = Field(default=None, max_length=80)


@router.post("/from-template", status_code=201)
async def from_template(body: FromTemplate, request: Request):
    t = next((t for t in TEMPLATES if t["id"] == body.template), None)
    if t is None:
        raise HTTPException(404, "Template not found")
    # Templates start disabled so a schedule never fires before you review it.
    return await create_workflow(WorkflowBody(name=body.name or t["name"], description=t["description"],
                                              enabled=False, definition=t["definition"],
                                              note=f"from template {t['id']}"), request)


def wf_or_404(wid):
    w = store.get_workflow(wid)
    if w is None:
        raise HTTPException(404, "Workflow not found")
    return w


@router.get("/approvals")
async def approvals(status: str = Query(default="pending", max_length=20)):
    sql = "SELECT a.*, w.name AS workflow_name FROM approvals a LEFT JOIN workflows w ON w.id=a.workflow_id"
    if status:
        return {"approvals": store.q(sql + " WHERE a.status=? ORDER BY a.created_at DESC LIMIT 200", (status,))}
    return {"approvals": store.q(sql + " ORDER BY a.created_at DESC LIMIT 200")}


class Decision(BaseModel):
    model_config = ConfigDict(extra="forbid")
    decision: str = Field(pattern="^(approve|reject)$")
    note: str | None = Field(default=None, max_length=1000)


@router.post("/approvals/{approval_id}")
async def decide(approval_id: str, body: Decision, request: Request):
    a = engine.decide(approval_id, body.decision == "approve", who(request), body.note)
    if a is None:
        raise HTTPException(409, "Approval not found or already decided")
    audit_log.record("workflow.approval", {"approval": approval_id, "decision": body.decision,
                                           "by": who(request)})
    return a


@router.get("/runs/{run_id}")
async def get_run(run_id: str):
    r = store.get_run(run_id)
    if r is None:
        raise HTTPException(404, "Run not found")
    r["definition"] = store.get_version(r["workflow_id"], r["version"])
    r["nodes"] = store.node_runs(run_id)
    r["approvals"] = store.q("SELECT * FROM approvals WHERE run_id=?", (run_id,))
    return r


@router.post("/runs/{run_id}/cancel")
async def cancel_run(run_id: str, request: Request):
    r = engine.cancel(run_id, who(request))
    if r is None:
        raise HTTPException(404, "Run not found")
    return r


@router.post("/runs/{run_id}/retry", status_code=201)
async def retry_run(run_id: str, request: Request):
    r = store.get_run(run_id)
    if r is None:
        raise HTTPException(404, "Run not found")
    return {"run_id": engine.start_run(r["workflow_id"], "retry", r.get("input"), who(request))}


@router.get("/{wid}")
async def get_workflow(wid: str):
    w = wf_or_404(wid)
    versions = store.q("SELECT workflow_id, version, note, created_by, created_at FROM versions "
                       "WHERE workflow_id=? ORDER BY version DESC", (wid,))
    runs = store.q("SELECT * FROM runs WHERE workflow_id=? ORDER BY started_at DESC LIMIT 50", (wid,))
    return {**wf_view(w), "versions": versions, "runs": runs}


@router.put("/{wid}")
async def update_workflow(wid: str, body: WorkflowBody, request: Request):
    w = wf_or_404(wid)
    check(body.definition)
    store.update("workflows", {"id": wid}, {"name": body.name, "description": body.description,
                                             "enabled": body.enabled, "updated_at": store.now()})
    if body.definition != w["definition"]:
        save_version(wid, body.definition, who(request), body.note)
    engine.reschedule(wid)
    audit_log.record("workflow.update", {"workflow": wid, "by": who(request)})
    return wf_view(store.get_workflow(wid))


@router.get("/{wid}/versions/{version}")
async def get_version(wid: str, version: int):
    d = store.get_version(wid, version)
    if d is None:
        raise HTTPException(404, "Version not found")
    return {"version": version, "definition": d}


@router.post("/{wid}/versions/{version}/restore")
async def restore_version(wid: str, version: int, request: Request):
    wf_or_404(wid)
    d = store.get_version(wid, version)
    if d is None:
        raise HTTPException(404, "Version not found")
    v = save_version(wid, d, who(request), f"restored version {version}")
    engine.reschedule(wid)
    return {"version": v}


@router.delete("/{wid}", status_code=204)
async def delete_workflow(wid: str):
    wf_or_404(wid)
    for r in store.q("SELECT id FROM runs WHERE workflow_id=? AND status IN ('running','waiting')", (wid,)):
        engine.cancel(r["id"], "delete")
    store.ex("DELETE FROM workflows WHERE id=?", (wid,))
    audit_log.record("workflow.delete", {"workflow": wid})


class RunBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    input: dict = Field(default_factory=dict)


@router.post("/{wid}/run", status_code=201)
async def run_workflow(wid: str, body: RunBody, request: Request):
    wf_or_404(wid)
    rid = engine.start_run(wid, "manual", body.input, who(request))
    audit_log.record("workflow.run", {"workflow": wid, "run": rid, "by": who(request)})
    return {"run_id": rid}


class CronCheck(BaseModel):
    model_config = ConfigDict(extra="forbid")
    schedule: str = Field(max_length=100)
    timezone: str = Field(default="UTC", max_length=60)


@router.post("/cron/preview")
async def cron_preview(body: CronCheck):
    from datetime import datetime, timezone
    try:
        t = datetime.now(timezone.utc)
        out = []
        for _ in range(5):
            t = cron.next_time(body.schedule, t, body.timezone)
            out.append(t.isoformat())
        return {"next": out}
    except cron.CronError as exc:
        raise HTTPException(422, str(exc))
