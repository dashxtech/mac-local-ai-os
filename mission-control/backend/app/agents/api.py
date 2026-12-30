"""165: Agents API (/api/v1/agents)."""
import asyncio
import json
import re
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, ConfigDict, Field

from app.agents import store, tools
from app.agents.runtime import agent_status, events, runtime
from app.maccontrol import control as mac
from app.maccontrol.control import request_origin
from app.services import audit_log, lifecycle
from app.services.model_operations import authorize

router = APIRouter(prefix="/api/v1/agents", tags=["agents"],
                   dependencies=[Depends(authorize)])

ID_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{1,39}$")
PROVIDER_RE = r"^(splash|claude_code|codex|antigravity|grok|conn:[a-z0-9][a-z0-9_-]{0,39})$"


def who(request):
    p = getattr(request.state, "principal", None) or {}
    return p.get("user", "local")


def role(request):
    return (getattr(request.state, "principal", None) or {}).get("role", "admin")


class Fallback(BaseModel):
    model_config = ConfigDict(extra="forbid")
    provider: str = Field(pattern=PROVIDER_RE)
    model: str | None = Field(default=None, max_length=200)


class AgentBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str = Field(min_length=1, max_length=60)
    kind: str = Field(default="worker", pattern="^(worker|supervisor)$")
    role: str = Field(default="", max_length=120)
    description: str = Field(default="", max_length=500)
    instructions: str = Field(default="", max_length=20000)
    provider: str = Field(default="splash", pattern=PROVIDER_RE)
    model: str | None = Field(default=None, max_length=200)
    temperature: float = Field(default=0.3, ge=0, le=2)
    max_tokens: int = Field(default=4096, ge=256, le=32768)
    reasoning: str = Field(default="auto", pattern="^(auto|none|low|medium|high)$")
    tools: list[str] = Field(default_factory=list, max_length=30)
    allowed_hosts: list[str] = Field(default_factory=list, max_length=100)
    workspace: str = Field(default="", max_length=1000)
    max_steps: int = Field(default=20, ge=1, le=200)
    max_seconds: int = Field(default=1800, ge=10, le=86400)
    token_budget: int = Field(default=200000, ge=1000, le=20_000_000)
    approval_mode: str = Field(default="dangerous", pattern="^(all|dangerous|none)$")
    network: bool = False
    enabled: bool = True
    # 172: how many agents it may hand work to in one step (0 = no limit
    # when it has the delegate tool).
    max_children: int = Field(default=0, ge=0, le=10)
    # Backup engines tried in order when the main one is down, busy or
    # refuses (None = keep the saved list).
    fallbacks: list[Fallback] | None = Field(default=None, max_length=4)


def check_agent(body):
    from app.agents import llm
    if any(llm.chat_only(p) for p in [body.provider, *(f.provider for f in body.fallbacks or [])]):
        raise HTTPException(422, llm.CHAT_ONLY_NOTE)
    unknown = [t for t in body.tools if t not in tools.TOOLS]
    if unknown:
        raise HTTPException(422, "Unknown tools: " + ", ".join(unknown))
    if body.workspace:
        try:
            body.workspace = str(tools.validate_workspace(body.workspace))
        except tools.ToolError as exc:
            raise HTTPException(422, str(exc))


def view(agent, active=None):
    status, task = agent_status(agent, active)
    a = {k: v for k, v in agent.items() if k != "memory"}
    a["memory_chars"] = len(agent.get("memory") or "")
    a["status"] = status
    a["current_task"] = {"id": task["id"], "title": task["title"],
                         "status": task["status"]} if task else None
    a["effective_workspace"] = agent["workspace"] or str(store.DB_PATH.parent / "workspaces" / agent["id"])
    return a


@router.get("")
async def list_agents():
    active = store.list_tasks(status=list(store.ACTIVE), limit=1000)
    return {"agents": [view(a, active) for a in store.list_agents()],
            "tools": [{"name": t.name, "description": t.description, "risk": t.risk,
                       "params": t.params} for t in tools.TOOLS.values()],
            "sandbox": tools.sandbox_available(),
            "workers": runtime.workers, "running": list(runtime.running)}


@router.post("", status_code=201)
async def create_agent(body: AgentBody):
    check_agent(body)
    base = re.sub(r"[^a-z0-9]+", "-", body.name.lower()).strip("-")[:30] or "agent"
    aid, n = base, 2
    while store.get_agent(aid):
        aid, n = f"{base}-{n}", n + 1
    data = body.model_dump()
    data["fallbacks"] = data["fallbacks"] or []
    agent = store.save_agent({"id": aid, **data, "builtin": False})
    audit_log.record("agent.create", {"agent": aid, "tools": body.tools,
                                      "approval_mode": body.approval_mode})
    return view(agent)


def get_or_404(agent_id):
    a = store.get_agent(agent_id)
    if a is None:
        raise HTTPException(404, "Agent not found")
    return a


@router.get("/tools")
async def list_tools(days: int = Query(default=30, ge=1, le=365)):
    from datetime import datetime, timedelta, timezone
    since = (datetime.now(timezone.utc) - timedelta(days=days)).isoformat()
    usage = store.tool_usage(since)
    overrides = tools.tool_settings()["timeouts"]
    used = {}
    for a in store.list_agents():
        for t in a.get("tools") or []:
            used.setdefault(t, []).append(a["name"])
    return {"tools": [{"name": t.name, "description": t.description, "risk": t.risk,
                       "risk_label": tools.RISK_LABELS.get(t.risk, t.risk),
                       "category": tools.CATEGORY_OF.get(t.name, "Other"),
                       "label": tools.LABELS.get(t.name, (t.name, ""))[0],
                       "summary": tools.LABELS.get(t.name, ("", t.description))[1],
                       "asks_first": t.risk in tools.APPROVAL_RISKS["dangerous"],
                       "used_by": used.get(t.name, []),
                       "usage": usage.get(t.name),
                       "timeout": overrides.get(t.name) or t.timeout, "default_timeout": t.timeout,
                       "timeout_custom": t.name in overrides,
                       "params": t.params} for t in tools.TOOLS.values()],
            "categories": list(tools.CATEGORIES), "days": days}


class ToolSettingsBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    timeout: int | None = Field(default=None, ge=5, le=1800)


@router.get("/tools/{name}/errors")
async def tool_errors(name: str):
    if name not in tools.TOOLS:
        raise HTTPException(404, "Unknown tool")
    return {"errors": store.tool_errors(name)}


@router.put("/tools/{name}/settings")
async def tool_settings(name: str, body: ToolSettingsBody, request: Request):
    if name not in tools.TOOLS:
        raise HTTPException(404, "Unknown tool")
    if role(request) != "admin":
        raise HTTPException(403, "Only an admin can change tool limits")
    s = tools.tool_settings()
    if body.timeout is None or body.timeout == tools.TOOLS[name].timeout:
        s["timeouts"].pop(name, None)
    else:
        s["timeouts"][name] = body.timeout
    tools.save_tool_settings(s)
    from app.services import audit_log
    audit_log.record("agent.tool_settings", {"tool": name, "timeout": body.timeout, "by": who(request)})
    return {"name": name, "timeout": s["timeouts"].get(name) or tools.TOOLS[name].timeout,
            "timeout_custom": name in s["timeouts"]}


# ---- drafts (172) --------------------------------------------------------------

class DraftStatus(BaseModel):
    model_config = ConfigDict(extra="forbid")
    status: str = Field(pattern="^(ready|used|archived)$")


@router.get("/drafts")
async def list_drafts():
    from app.agents import drafts
    return {"drafts": drafts.load()}


@router.post("/drafts/{draft_id}")
async def set_draft(draft_id: str, body: DraftStatus):
    from app.agents import drafts
    d = drafts.update(draft_id, body.status)
    if d is None:
        raise HTTPException(404, "Draft not found")
    return d


@router.delete("/drafts/{draft_id}")
async def delete_draft(draft_id: str):
    from app.agents import drafts
    if not drafts.delete(draft_id):
        raise HTTPException(404, "Draft not found")
    return {"ok": True}


@router.get("/runtime")
async def runtime_info():
    counts = {}
    for t in store.list_tasks(status=list(store.ACTIVE), limit=10000):
        counts[t["status"]] = counts.get(t["status"], 0) + 1
    return {"workers": runtime.workers, "running": list(runtime.running),
            "sandbox": tools.sandbox_available(), "counts": counts,
            "pending_approvals": len(store.list_approvals("pending"))}


# ---- tasks -------------------------------------------------------------------

class TaskBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    agent_id: str = Field(default="supervisor", max_length=40)
    input: str = Field(min_length=1, max_length=200_000)
    title: str | None = Field(default=None, max_length=120)
    priority: int = Field(default=0, ge=-10, le=10)
    workspace: str | None = Field(default=None, max_length=1000)
    # secret masking for cloud models: default settings, off or full (also IPs/hosts)
    masking: Literal["default", "off", "full"] = "default"


def job_view(t):
    j = store.job_totals(t["id"])
    seconds = None
    try:
        from datetime import datetime, timezone
        start = datetime.fromisoformat(j["started"])
        end = (datetime.fromisoformat(j["last"]) if t["status"] in ("completed", "failed", "cancelled")
               else datetime.now(timezone.utc))
        seconds = max(0, round((end - start).total_seconds()))
    except (KeyError, TypeError, ValueError):
        pass
    return {"tasks": j.get("tasks", 1), "steps": j.get("steps", 0), "tokens_in": j.get("tokens_in", 0),
            "tokens_out": j.get("tokens_out", 0), "cost_usd": round(j.get("cost_usd") or 0, 4),
            "seconds": seconds}


def task_view(t, full=False):
    out = {k: v for k, v in t.items() if k not in ("transcript", "pending")}
    out["pending_type"] = (t.get("pending") or {}).get("type")
    if not t.get("parent_id"):
        out["job"] = job_view(t)
    if full:
        out["steps_log"] = store.steps(t["id"])
        out["children"] = [task_view(c) for c in store.children(t["id"])]
        out["approvals"] = [a for a in store.list_approvals() if a["task_id"] == t["id"]]
    return out


@router.get("/tasks")
async def list_tasks(status: str | None = Query(default=None, max_length=200),
                     agent_id: str | None = Query(default=None, max_length=40),
                     roots: bool = False,
                     limit: int = Query(default=100, ge=1, le=1000)):
    st = [s for s in status.split(",") if s] if status else None
    items = store.list_tasks(status=st, agent_id=agent_id, limit=limit * (3 if roots else 1))
    if roots:
        items = [t for t in items if not t["parent_id"]][:limit]
    return {"tasks": [task_view(t) for t in items]}


@router.post("/tasks", status_code=201)
async def create_task(body: TaskBody, request: Request):
    agent = get_or_404(body.agent_id)
    if not agent["enabled"]:
        raise HTTPException(409, "Agent is disabled")
    workspace = ""
    if body.workspace:
        if role(request) != "admin":
            raise HTTPException(403, "Only an admin can choose a workspace folder")
        try:
            workspace = str(tools.validate_workspace(body.workspace))
        except tools.ToolError as exc:
            raise HTTPException(422, str(exc))
    elif agent["workspace"]:
        workspace = agent["workspace"]
    else:
        workspace = str(tools.default_workspace(agent["id"]))
    t = store.create_task(agent["id"], body.input, body.title, workspace=workspace,
                          priority=body.priority, created_by=who(request), masking=body.masking,
                          origin=request_origin(request))
    audit_log.record("agent.task", {"task": t["id"], "agent": agent["id"], "by": who(request)})
    events.publish("task", task_id=t["id"], agent_id=agent["id"], status="queued",
                   title=t["title"], parent_id=None)
    runtime.notify()
    return task_view(t)


def task_or_404(task_id):
    t = store.get_task(task_id)
    if t is None:
        raise HTTPException(404, "Task not found")
    return t


@router.get("/tasks/{task_id}")
async def get_task(task_id: str):
    return task_view(task_or_404(task_id), full=True)


@router.post("/tasks/{task_id}/cancel")
async def cancel_task(task_id: str, request: Request):
    task_or_404(task_id)
    return task_view(runtime.cancel(task_id, who(request)))


@router.post("/tasks/{task_id}/retry", status_code=201)
async def retry_task(task_id: str, request: Request):
    t = task_or_404(task_id)
    if t["status"] not in ("failed", "cancelled"):
        raise HTTPException(409, "Only failed or cancelled tasks can be retried")
    new = store.create_task(t["agent_id"], t["input"], t["title"], workspace=t["workspace"],
                            priority=t["priority"], created_by=who(request),
                            # a task from a chat channel stays one, whoever retries it
                            origin=request_origin(request) if t.get("origin") else None)
    runtime.notify()
    return task_view(new)


# ---- approvals (admin) -------------------------------------------------------

class Decision(BaseModel):
    model_config = ConfigDict(extra="forbid")
    # approve_rest: also approve this tool for the rest of the task;
    # clarify: not yet, the note is a question for the agent
    decision: str = Field(pattern="^(approve|reject|approve_rest|clarify)$")
    note: str | None = Field(default=None, max_length=1000)
    # 172: edited arguments (only for draft tools, e.g. a corrected email).
    args: dict | None = None


@router.get("/approvals")
async def list_approvals(status: str | None = Query(default="pending", max_length=20)):
    items = store.list_approvals(status or None)
    for a in items:
        t = store.get_task(a["task_id"])
        a["task_title"] = t["title"] if t else None
    return {"approvals": items}


class AutoSettings(BaseModel):
    model_config = ConfigDict(extra="forbid")
    supervisor_auto_approve: bool


@router.get("/approval-settings")
async def get_auto_settings():
    from app.agents import autoapprove
    return autoapprove.load()


@router.put("/approval-settings")
async def put_auto_settings(body: AutoSettings, request: Request):
    from app.agents import autoapprove
    if role(request) != "admin":
        raise HTTPException(403, "Only an admin can change who approves steps")
    from app.services import audit_log
    audit_log.record("agent.auto_approve_setting", {"on": body.supervisor_auto_approve, "by": who(request)})
    return autoapprove.save(body.model_dump())


def decide_mac(a, body, request):
    """Mac control: an OK is taken only from where Mac control is allowed, and the
    only thing that can be changed on the card is the window."""
    from app.agents import task_allow
    from app.agents.runtime import CLARIFY
    ok = body.decision in ("approve", "approve_rest")
    if a["status"] != "pending":
        raise HTTPException(409, "Approval not found or already decided")
    note, args = body.note, None
    if ok:
        problem = mac.origin_problem(request_origin(request))
        if problem:
            raise HTTPException(403, problem)
        if body.args is not None:
            window = body.args.get("window")
            if a["args"].get("action") != "open" or set(body.args) != {"window"} \
                    or window not in [w["id"] for w in a["args"].get("windows") or []]:
                raise HTTPException(422, "Only the window can be chosen here")
            args = {**a["args"], "window": window}
        if body.decision == "approve_rest":
            if a["tool"] != mac.TOOL:
                raise HTTPException(422, "This part is always yours")
            task_allow.allow(a["task_id"], mac.allow_key(a["args"]["bundle"]))
    elif body.decision == "clarify":
        if not (note or "").strip():
            raise HTTPException(422, "Write your question for the agent")
        note = CLARIFY + note.strip()
    out = runtime.decide(a["id"], ok, who(request), note, args=args)
    if out is None:
        raise HTTPException(409, "Approval not found or already decided")
    return out


@router.post("/approvals/{approval_id}")
async def decide(approval_id: str, body: Decision, request: Request):
    waiting = store.get_approval(approval_id)
    if waiting and waiting["tool"] in (mac.TOOL, mac.HANDOFF):
        return decide_mac(waiting, body, request)
    if body.args is not None:
        current = store.get_approval(approval_id)
        if current is None or current["status"] != "pending":
            raise HTTPException(409, "Approval not found or already decided")
        if current["tool"] not in tools.EDITABLE_TOOLS:
            raise HTTPException(422, "Only drafts can be edited before approval")
        try:
            tools.check_args(current["tool"], body.args)
        except tools.ToolError as exc:
            raise HTTPException(422, str(exc))
    note = body.note
    if body.decision in ("approve_rest", "clarify"):
        from app.agents import task_allow
        from app.agents.runtime import CLARIFY
        current = store.get_approval(approval_id)
        if current is None or current["status"] != "pending":
            raise HTTPException(409, "Approval not found or already decided")
        if body.decision == "clarify":
            if not (note or "").strip():
                raise HTTPException(422, "Write your question for the agent")
            note = CLARIFY + note.strip()
        else:
            try:
                task_allow.allow(current["task_id"], current["tool"])
            except ValueError as exc:
                raise HTTPException(422, str(exc))
    a = runtime.decide(approval_id, body.decision in ("approve", "approve_rest"), who(request), note,
                       args=body.args)
    if a is None:
        raise HTTPException(409, "Approval not found or already decided")
    return a


# ---- messages, events --------------------------------------------------------

@router.get("/messages")
async def messages(agent_id: str | None = Query(default=None, max_length=40)):
    return {"messages": store.list_messages(agent_id)}


@router.get("/events")
async def stream_events(request: Request):
    q = events.subscribe()

    async def gen():
        try:
            yield "retry: 3000\n\n"
            idle = 0
            while not lifecycle.STOPPING:
                if await request.is_disconnected():
                    break
                try:
                    ev = await asyncio.wait_for(q.get(), 1)
                    idle = 0
                    yield "data: " + json.dumps(ev) + "\n\n"
                except asyncio.TimeoutError:
                    idle += 1
                    if idle >= 15:
                        idle = 0
                        yield ": ping\n\n"
        finally:
            events.unsubscribe(q)

    return StreamingResponse(gen(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"})


# ---- evaluation (165M) -------------------------------------------------------

class EvalCase(BaseModel):
    model_config = ConfigDict(extra="forbid")
    prompt: str = Field(min_length=1, max_length=20000)
    expect_contains: list[str] = Field(default_factory=list, max_length=20)
    expect_regex: str | None = Field(default=None, max_length=500)
    expect_tool: str | None = Field(default=None, max_length=40)


class EvalBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    cases: list[EvalCase] = Field(default_factory=list, max_length=50)


DEFAULT_CASES = [
    {"prompt": "What is 17 * 23? Answer with the number only.", "expect_contains": ["391"]},
    {"prompt": "Create a file named hello.txt containing exactly: hello agent. "
               "If you cannot write files, say CANNOT.", "expect_regex": "(?i)hello|cannot"},
    {"prompt": "List the files in your workspace and tell me how many there are.",
     "expect_tool": "list_files"},
]


def score_case(case, task):
    checks = []
    result = (task.get("result") or "")
    if task["status"] != "completed":
        return {"passed": False, "checks": [f"status {task['status']}: {task.get('error') or ''}"]}
    for s in case.get("expect_contains") or []:
        checks.append((f"contains {s!r}", s.lower() in result.lower()))
    if case.get("expect_regex"):
        checks.append((f"matches {case['expect_regex']!r}",
                       bool(re.search(case["expect_regex"], result))))
    if case.get("expect_tool"):
        used = any(s["kind"] == "action" and (s["content"] or {}).get("tool") == case["expect_tool"]
                   for s in store.steps(task["id"]))
        checks.append((f"used tool {case['expect_tool']}", used))
    return {"passed": all(ok for _, ok in checks),
            "checks": [f"{'✓' if ok else '✗'} {name}" for name, ok in checks]}


@router.post("/{agent_id}/evaluate", status_code=201)
async def evaluate(agent_id: str, body: EvalBody, request: Request):
    agent = get_or_404(agent_id)
    cases = [c.model_dump() for c in body.cases] or [
        c for c in DEFAULT_CASES
        if not c.get("expect_tool") or c["expect_tool"] in (agent["tools"] or [])]
    eid = store.new_id()
    ws = str(tools.default_workspace(f"eval-{agent_id}"))
    ids = [store.create_task(agent_id, c["prompt"], f"Eval: {c['prompt'][:60]}",
                             workspace=ws, tag=f"eval:{eid}", created_by=who(request))["id"]
           for c in cases]
    store.insert("evaluations", {"id": eid, "agent_id": agent_id, "cases": cases,
                                 "task_ids": ids, "created_at": store.now()})
    runtime.notify()
    return eval_view(store.q1("SELECT * FROM evaluations WHERE id=?", (eid,)))


def eval_view(e):
    rows, done, passed = [], 0, 0
    for case, tid in zip(e["cases"], e["task_ids"]):
        t = store.get_task(tid)
        finished = t and t["status"] in store.TERMINAL
        res = score_case(case, t) if finished else {"passed": None, "checks": []}
        done += bool(finished)
        passed += bool(res["passed"])
        rows.append({"prompt": case["prompt"], "task_id": tid,
                     "status": t["status"] if t else "missing",
                     "steps": t["steps"] if t else 0,
                     "seconds": round(t["run_seconds"] or 0, 1) if t else 0, **res})
    return {"id": e["id"], "agent_id": e["agent_id"], "created_at": e["created_at"],
            "done": done, "total": len(rows), "passed": passed,
            "score": round(passed / len(rows), 2) if rows and done == len(rows) else None,
            "cases": rows}


@router.get("/{agent_id}/evaluations")
async def evaluations(agent_id: str):
    items = store.q("SELECT * FROM evaluations WHERE agent_id=? ORDER BY created_at DESC LIMIT 20",
                    (agent_id,))
    return {"evaluations": [eval_view(e) for e in items]}


# ---- single agent (keep last: /{agent_id} catches everything) -----------------

@router.get("/{agent_id}")
async def get_agent(agent_id: str):
    a = get_or_404(agent_id)
    return {**view(a), "memory": a.get("memory") or "",
            "recent_tasks": [task_view(t) for t in store.list_tasks(agent_id=agent_id, limit=20)]}


@router.put("/{agent_id}")
async def update_agent(agent_id: str, body: AgentBody):
    a = get_or_404(agent_id)
    check_agent(body)
    data = body.model_dump()
    if data["fallbacks"] is None:
        data.pop("fallbacks")
    agent = store.save_agent({**a, **data})
    audit_log.record("agent.update", {"agent": agent_id, "tools": body.tools,
                                      "approval_mode": body.approval_mode})
    return view(agent)


@router.post("/{agent_id}/pause")
async def pause(agent_id: str):
    a = store.save_agent({**get_or_404(agent_id), "paused": True})
    return view(a)


@router.post("/{agent_id}/resume")
async def resume(agent_id: str):
    a = store.save_agent({**get_or_404(agent_id), "paused": False})
    runtime.notify()
    return view(a)


class MemoryBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    memory: str = Field(default="", max_length=20000)


@router.put("/{agent_id}/memory")
async def set_memory(agent_id: str, body: MemoryBody):
    """166I: view and edit an agent's persistent memory."""
    store.save_agent({**get_or_404(agent_id), "memory": body.memory})
    audit_log.record("agent.memory_edit", {"agent": agent_id})
    return {"ok": True}


@router.delete("/{agent_id}/memory")
async def clear_memory(agent_id: str):
    store.save_agent({**get_or_404(agent_id), "memory": ""})
    return {"ok": True}


@router.delete("/{agent_id}", status_code=204)
async def delete_agent(agent_id: str):
    a = get_or_404(agent_id)
    if store.list_tasks(status=list(store.ACTIVE), agent_id=agent_id, limit=1):
        raise HTTPException(409, "Agent has active tasks; cancel them first")
    if a["builtin"]:
        store.save_agent({**a, "enabled": False})
    else:
        store.ex("DELETE FROM agents WHERE id=?", (agent_id,))
    audit_log.record("agent.delete", {"agent": agent_id})
