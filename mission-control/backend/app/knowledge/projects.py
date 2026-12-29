"""166J/166L + module 03: projects (folder + knowledge + agents, goals with due
dates, deadline, notes, activity history, AI results, budget and spend) and
workspace management (file browser, Git status/diff, commit, revert)."""
import asyncio
import json
import os
import re
import shutil
import subprocess
import time
import uuid
from datetime import date
from pathlib import Path

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel, ConfigDict, Field

from app.agents import tools as agent_tools
from app.core.config import DATA_DIR
from app.services import audit_log
from app.services.model_operations import authorize

PROJECTS_FILE = DATA_DIR / "projects.json"

router = APIRouter(prefix="/api/v1/projects", tags=["projects"],
                   dependencies=[Depends(authorize)])
ws_router = APIRouter(prefix="/api/v1/workspaces", tags=["workspaces"],
                      dependencies=[Depends(authorize)])


def load():
    try:
        data = json.loads(PROJECTS_FILE.read_text())
        return data if isinstance(data, list) else []
    except (OSError, ValueError):
        return []


def save(items):
    PROJECTS_FILE.parent.mkdir(parents=True, exist_ok=True)
    tmp = PROJECTS_FILE.with_suffix(".tmp")
    tmp.write_text(json.dumps(items, indent=1))
    os.chmod(tmp, 0o600)
    os.replace(tmp, PROJECTS_FILE)


def get(pid):
    return next((p for p in load() if p["id"] == pid), None)


HISTORY_MAX = 300


def remember(p, kind, text):
    """Adds an entry to the project's own activity history (newest last)."""
    hist = p.setdefault("history", [])
    hist.append({"ts": time.time(), "kind": kind, "text": text[:300]})
    del hist[:-HISTORY_MAX]


def check_date(value, what):
    if not value:
        return ""
    try:
        return date.fromisoformat(value).isoformat()
    except ValueError:
        raise HTTPException(422, f"{what} must be a date like 2026-12-31")


def progress(p):
    goals = p.get("goals") or []
    done = sum(1 for g in goals if g.get("done"))
    return {"goals_total": len(goals), "goals_done": done}


def project_spend(days=30):
    """{project id: {cost, currency, requests, tokens}} for the last days."""
    try:
        from app.usage import ledger
        s = ledger.summary(days)
    except Exception:  # noqa: BLE001
        return {}, "USD"
    return ({b["key"]: {"cost": b["cost"], "requests": b["requests"],
                        "tokens": b["prompt_tokens"] + b["completion_tokens"]}
             for b in s.get("by_project", [])}, s.get("currency", "USD"))


class ProjectBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str = Field(min_length=1, max_length=80)
    description: str = Field(default="", max_length=2000)
    goal: str = Field(default="", max_length=4000)
    folder: str = Field(default="", max_length=1000)
    collections: list[str] = Field(default_factory=list, max_length=20)
    agents: list[str] = Field(default_factory=list, max_length=20)
    status: str = Field(default="active", pattern="^(active|paused|done)$")
    deadline: str = Field(default="", max_length=10)
    notes: str = Field(default="", max_length=50_000)


def validate(body):
    body.deadline = check_date(body.deadline, "Deadline")
    if body.folder:
        try:
            body.folder = str(agent_tools.validate_workspace(body.folder))
        except agent_tools.ToolError as exc:
            raise HTTPException(422, str(exc))
    from app.knowledge import store as kstore
    for c in body.collections:
        if not kstore.get_collection(c):
            raise HTTPException(422, f"Unknown collection {c}")


@router.get("")
async def list_projects():
    from app.agents import store as astore
    out = []
    spend, cur = await asyncio.to_thread(project_spend)
    for p in load():
        tasks = astore.q("SELECT status, COUNT(*) AS n FROM tasks WHERE tag=? AND parent_id IS NULL "
                         "GROUP BY status", (f"project:{p['id']}",))
        view = {k: v for k, v in p.items() if k not in ("history", "notes")}
        out.append({**view, **progress(p), "tasks": {t["status"]: t["n"] for t in tasks},
                    "spend": spend.get(p["id"]), "currency": cur})
    return {"projects": out}


@router.post("", status_code=201)
async def create_project(body: ProjectBody):
    validate(body)
    items = load()
    base = re.sub(r"[^a-z0-9]+", "-", body.name.lower()).strip("-")[:30] or "project"
    pid, n = base, 2
    while any(p["id"] == pid for p in items):
        pid, n = f"{base}-{n}", n + 1
    from app.agents.store import now
    p = {"id": pid, **body.model_dump(), "goals": [], "created_at": now()}
    remember(p, "created", f"Project created: {body.name}")
    items.append(p)
    save(items)
    audit_log.record("project.create", {"project": pid, "folder": body.folder})
    return p


@router.put("/{pid}")
async def update_project(pid: str, body: ProjectBody):
    validate(body)
    items = load()
    for i, p in enumerate(items):
        if p["id"] == pid:
            new = {**p, **body.model_dump()}
            if p.get("status") != body.status:
                remember(new, "status", {"active": "Project resumed", "paused": "Project paused",
                                         "done": "Project marked as done"}[body.status])
            if p.get("deadline", "") != body.deadline:
                remember(new, "deadline", f"Deadline set to {body.deadline}" if body.deadline else "Deadline removed")
            if p.get("goal", "") != body.goal:
                remember(new, "edit", "Main goal changed")
            items[i] = new
            save(items)
            return new
    raise HTTPException(404, "Project not found")


# ---- goals (milestones with due dates) -----------------------------------------

class GoalBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    text: str = Field(min_length=1, max_length=500)
    due: str = Field(default="", max_length=10)
    done: bool = False


def _edit(pid, fn):
    items = load()
    for i, p in enumerate(items):
        if p["id"] == pid:
            result = fn(p)
            items[i] = p
            save(items)
            return result
    raise HTTPException(404, "Project not found")


@router.post("/{pid}/goals", status_code=201)
async def add_goal(pid: str, body: GoalBody):
    due = check_date(body.due, "Due date")

    def fn(p):
        from app.agents.store import now
        g = {"id": uuid.uuid4().hex[:10], "text": body.text.strip(), "due": due, "done": body.done,
             "done_at": now() if body.done else None, "created_at": now()}
        p.setdefault("goals", []).append(g)
        remember(p, "goal", f"Goal added: {g['text']}")
        return g
    return _edit(pid, fn)


@router.put("/{pid}/goals/{gid}")
async def update_goal(pid: str, gid: str, body: GoalBody):
    due = check_date(body.due, "Due date")

    def fn(p):
        from app.agents.store import now
        g = next((g for g in p.get("goals", []) if g["id"] == gid), None)
        if g is None:
            raise HTTPException(404, "Goal not found")
        if body.done and not g.get("done"):
            remember(p, "goal_done", f"Goal done: {body.text.strip()}")
            g["done_at"] = now()
        elif not body.done and g.get("done"):
            remember(p, "goal", f"Goal reopened: {body.text.strip()}")
            g["done_at"] = None
        g.update(text=body.text.strip(), due=due, done=body.done)
        return g
    return _edit(pid, fn)


@router.delete("/{pid}/goals/{gid}", status_code=204)
async def delete_goal(pid: str, gid: str):
    def fn(p):
        goals = p.get("goals", [])
        g = next((g for g in goals if g["id"] == gid), None)
        if g is None:
            raise HTTPException(404, "Goal not found")
        p["goals"] = [x for x in goals if x["id"] != gid]
        remember(p, "goal", f"Goal removed: {g['text']}")
    _edit(pid, fn)


# ---- one project: everything on one page ------------------------------------------

TASK_EVENTS = {"completed": "finished", "failed": "failed", "cancelled": "was cancelled"}


def _ts(iso):
    from datetime import datetime
    try:
        return datetime.fromisoformat(str(iso).replace("Z", "+00:00")).timestamp()
    except ValueError:
        return 0.0


@router.get("/{pid}")
async def project_detail(pid: str):
    from app.agents import store as astore
    p = get(pid)
    if p is None:
        raise HTTPException(404, "Project not found")
    names = {a["id"]: a["name"] for a in astore.list_agents()}
    rows = astore.list_tasks(tag=f"project:{pid}", limit=300)
    roots = [t for t in rows if not t["parent_id"]][:60]
    tasks = [{"id": t["id"], "agent_id": t["agent_id"], "agent": names.get(t["agent_id"], t["agent_id"]),
              "title": t["title"], "status": t["status"], "created_at": t["created_at"],
              "finished_at": t["finished_at"], "error": t["error"],
              "result": (t["result"] or "")[:6000] or None, "cost_usd": t["cost_usd"],
              "helpers": sum(1 for c in rows if c["parent_id"] == t["id"])} for t in roots]
    activity = [{**h} for h in p.get("history", [])]
    for t in roots:
        who = names.get(t["agent_id"], t["agent_id"])
        activity.append({"ts": _ts(t["created_at"]), "kind": "task", "text": f"{who} started: {t['title']}"})
        if t["status"] in TASK_EVENTS and t["finished_at"]:
            activity.append({"ts": _ts(t["finished_at"]), "kind": "task_" + t["status"],
                             "text": f"{who} {TASK_EVENTS[t['status']]}: {t['title']}"})
    activity.sort(key=lambda a: a["ts"], reverse=True)
    spend, cur = await asyncio.to_thread(project_spend)
    budgets = []
    try:
        from app.usage import budgets as bmod
        budgets = [b for b in await asyncio.to_thread(bmod.all_status)
                   if b["scope"] == "project" and b["target"] == pid]
    except Exception:  # noqa: BLE001
        pass
    from app.knowledge import store as kstore
    cols = [{"id": c, "name": (kstore.get_collection(c) or {}).get("name", c)} for c in p.get("collections", [])]
    return {**{k: v for k, v in p.items() if k != "history"}, **progress(p),
            "goals": p.get("goals", []), "tasks": tasks, "activity": activity[:200],
            "spend": spend.get(pid), "currency": cur, "budgets": budgets,
            "collections_info": cols, "agents_info": [{"id": a, "name": names.get(a, a)} for a in p.get("agents", [])]}


@router.delete("/{pid}", status_code=204)
async def delete_project(pid: str):
    items = load()
    rest = [p for p in items if p["id"] != pid]
    if len(rest) == len(items):
        raise HTTPException(404, "Project not found")
    save(rest)


class ProjectTask(BaseModel):
    model_config = ConfigDict(extra="forbid")
    input: str = Field(min_length=1, max_length=200_000)
    agent_id: str = Field(default="supervisor", max_length=40)


@router.post("/{pid}/tasks", status_code=201)
async def project_task(pid: str, body: ProjectTask, request: Request):
    from app.maccontrol.control import request_origin
    """Run an agent task inside the project folder with the project knowledge."""
    from app.agents import store as astore
    from app.agents.runtime import runtime
    p = get(pid)
    if p is None:
        raise HTTPException(404, "Project not found")
    agent = astore.get_agent(body.agent_id)
    if agent is None or not agent["enabled"]:
        raise HTTPException(404, "Agent not found or disabled")
    ws = p["folder"] or str(agent_tools.default_workspace(f"project-{pid}"))
    header = f"Project: {p['name']}\n"
    if p.get("goal"):
        header += f"Project goal: {p['goal']}\n"
    if p.get("deadline"):
        header += f"Project deadline: {p['deadline']}\n"
    open_goals = [g for g in p.get("goals", []) if not g.get("done")]
    if open_goals:
        header += "Open milestones:\n" + "".join(
            f"- {g['text']}" + (f" (due {g['due']})" if g.get("due") else "") + "\n" for g in open_goals[:20])
    if p.get("collections"):
        header += ("Project knowledge collections (use search_knowledge): "
                   + ", ".join(p["collections"]) + "\n")
    t = astore.create_task(agent["id"], header + "\n" + body.input,
                           title=body.input.strip().splitlines()[0][:120],
                           workspace=ws, tag=f"project:{pid}", origin=request_origin(request))
    runtime.notify()
    return {k: v for k, v in t.items() if k not in ("transcript", "pending")}


@router.get("/{pid}/tasks")
async def project_tasks(pid: str):
    from app.agents import store as astore
    items = astore.list_tasks(tag=f"project:{pid}", limit=100)
    return {"tasks": [{k: v for k, v in t.items() if k not in ("transcript", "pending")}
                      for t in items]}


# ---- workspaces ------------------------------------------------------------------

def workspaces():
    """Agent folders, project folders and agent custom folders."""
    from app.agents import store as astore
    out = {}
    root = DATA_DIR / "workspaces"
    if root.exists():
        for d in sorted(root.iterdir()):
            if d.is_dir():
                out[f"ws:{d.name}"] = {"id": f"ws:{d.name}", "name": d.name, "kind": "agent",
                                       "path": str(d.resolve())}
    for a in astore.list_agents():
        if a["workspace"]:
            out[f"agent:{a['id']}"] = {"id": f"agent:{a['id']}", "name": a["name"],
                                       "kind": "agent-folder", "path": a["workspace"]}
    for p in load():
        if p.get("folder"):
            out[f"project:{p['id']}"] = {"id": f"project:{p['id']}", "name": p["name"],
                                         "kind": "project", "path": p["folder"]}
    return out


def ws_path(wid):
    w = workspaces().get(wid)
    if w is None:
        raise HTTPException(404, "Workspace not found")
    return Path(w["path"])


def git(root, *args, timeout=30):
    if not shutil.which("git"):
        raise HTTPException(501, "git is not installed")
    p = subprocess.run(["git", "-C", str(root), *args], capture_output=True, text=True,
                       timeout=timeout, env={**os.environ, "GIT_TERMINAL_PROMPT": "0"})
    return p.returncode, p.stdout, p.stderr


@ws_router.get("")
async def list_workspaces():
    items = []
    for w in workspaces().values():
        p = Path(w["path"])
        items.append({**w, "exists": p.is_dir(), "git": (p / ".git").exists()})
    return {"workspaces": items}


@ws_router.get("/files")
async def files(id: str = Query(max_length=200), path: str = Query(default=".", max_length=1000)):
    root = ws_path(id)
    try:
        base = agent_tools.inside(root, path)
    except agent_tools.ToolError as exc:
        raise HTTPException(400, str(exc))
    if base.is_file():
        if base.stat().st_size > 1_000_000:
            raise HTTPException(413, "File too large to preview")
        return {"path": str(base.relative_to(root)), "content": base.read_text(errors="replace")}
    entries = []
    for p in sorted(base.iterdir(), key=lambda x: (not x.is_dir(), x.name.lower()))[:1000]:
        if p.name == ".git":
            continue
        entries.append({"name": p.name, "dir": p.is_dir(),
                        "size": p.stat().st_size if p.is_file() else None})
    return {"path": str(base.relative_to(root)) if base != root else ".", "entries": entries}


@ws_router.get("/git")
async def git_state(id: str = Query(max_length=200)):
    root = ws_path(id)
    if not (root / ".git").exists():
        return {"git": False}
    _, status, _ = await asyncio.to_thread(git, root, "status", "--porcelain=v1", "--branch")
    _, diff, _ = await asyncio.to_thread(git, root, "diff", "HEAD", "--stat", "--patch")
    _, log, _ = await asyncio.to_thread(git, root, "log", "--oneline", "-15")
    return {"git": True, "status": status, "diff": diff[:400_000], "log": log}


class GitInit(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: str = Field(max_length=200)


@ws_router.post("/git/init")
async def git_init(body: GitInit):
    root = ws_path(body.id)
    code, out, err = await asyncio.to_thread(git, root, "init")
    if code:
        raise HTTPException(500, err[-300:])
    audit_log.record("workspace.git_init", {"workspace": body.id})
    return {"ok": True}


class Commit(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: str = Field(max_length=200)
    message: str = Field(min_length=1, max_length=2000)


@ws_router.post("/git/commit")
async def commit(body: Commit):
    """Accept the changes in the workspace (commit all)."""
    root = ws_path(body.id)
    await asyncio.to_thread(git, root, "add", "-A")
    code, out, err = await asyncio.to_thread(
        git, root, "-c", "user.name=Local AI OS", "-c", "user.email=agents@local-ai-os.local",
        "commit", "-m", body.message)
    if code:
        raise HTTPException(409, (out + err).strip()[-400:] or "Nothing to commit")
    audit_log.record("workspace.commit", {"workspace": body.id})
    return {"ok": True, "output": out[-1000:]}


class Revert(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: str = Field(max_length=200)
    paths: list[str] = Field(default_factory=list, max_length=500)
    include_untracked: bool = False


@ws_router.post("/git/revert")
async def revert(body: Revert):
    """Discard uncommitted changes (all, or the given paths)."""
    root = ws_path(body.id)
    paths = []
    for p in body.paths:
        try:
            paths.append(str(agent_tools.inside(root, p).relative_to(root.resolve())))
        except agent_tools.ToolError as exc:
            raise HTTPException(400, str(exc))
    code, _, err = await asyncio.to_thread(git, root, "restore", "--staged", "--worktree",
                                           "--", *(paths or ["."]))
    if code and "did not match" not in err:
        raise HTTPException(409, err[-400:])
    if body.include_untracked:
        await asyncio.to_thread(git, root, "clean", "-fd", "--", *(paths or ["."]))
    audit_log.record("workspace.revert", {"workspace": body.id, "paths": paths or ["."],
                                          "untracked": body.include_untracked})
    return {"ok": True}
