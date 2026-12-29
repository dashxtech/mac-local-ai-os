"""Hub widgets: the latest result of a workflow or automation, pinned on the Hub.

A widget shows what one of your automations or workflows produced last
(e.g. "Morning briefing", "Server status", "New invoices"), when it ran and
whether it worked, with a button to run it again. Nothing new runs on its
own: widgets only read the existing run history.
"""
import json
import os
import uuid

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field

from app.core.config import DATA_DIR

FILE = DATA_DIR / "widgets.json"
MAX_WIDGETS = 12
MAX_TEXT = 4000


def load():
    try:
        d = json.loads(FILE.read_text())
        items = d.get("widgets") if isinstance(d, dict) else None
    except (OSError, ValueError):
        items = None
    return [w for w in items or [] if isinstance(w, dict) and w.get("kind") in ("automation", "workflow")]


def save(items):
    FILE.parent.mkdir(parents=True, exist_ok=True)
    tmp = FILE.with_suffix(".tmp")
    tmp.write_text(json.dumps({"widgets": items}, indent=1))
    os.replace(tmp, FILE)


def _text(value):
    """A run output -> readable text."""
    if value is None:
        return ""
    if isinstance(value, str):
        return value
    if isinstance(value, dict):
        for k in ("text", "result", "content", "answer", "summary", "body", "message", "output"):
            if isinstance(value.get(k), str) and value[k].strip():
                return value[k]
    return json.dumps(value, ensure_ascii=False, indent=1)


def automation_result(aid):
    from app.services import automations
    a = automations.get(aid)
    if not a:
        return {"missing": True}
    runs = automations.runs(aid, 50)
    last = runs[0] if runs else None
    good = next((r for r in runs if r.get("status") == "done"), None)
    text = ""
    if good:
        outs = [s.get("output") for s in good.get("steps") or [] if s.get("status") == "done" and s.get("output")]
        ai = [s.get("output") for s in good.get("steps") or [] if s.get("type") in ("ask_ai", "agent") and s.get("output")]
        text = (ai or outs or [""])[-1]
    return {"name": a["name"], "text": str(text)[:MAX_TEXT], "at": (good or {}).get("finished_at"),
            "last_status": (last or {}).get("status"), "last_at": (last or {}).get("finished_at") or (last or {}).get("started_at"),
            "error": (last or {}).get("error") if (last or {}).get("status") == "failed" else None,
            "running": bool(last and last.get("status") == "running")}


def workflow_result(wid):
    from app.workflows import store
    w = store.q1("SELECT * FROM workflows WHERE id=?", (wid,))
    if not w:
        return {"missing": True}
    last = store.q1("SELECT * FROM runs WHERE workflow_id=? ORDER BY started_at DESC LIMIT 1", (wid,))
    good = store.q1("SELECT * FROM runs WHERE workflow_id=? AND status='completed' ORDER BY started_at DESC LIMIT 1", (wid,))
    text = ""
    if good:
        nodes = store.q("SELECT * FROM node_runs WHERE run_id=? AND status='completed' ORDER BY finished_at DESC", (good["id"],))
        for n in nodes:
            t = _text(n.get("output"))
            if t.strip():
                text = t
                break
    return {"name": w["name"], "text": text[:MAX_TEXT], "at": (good or {}).get("finished_at"),
            "last_status": (last or {}).get("status"), "last_at": (last or {}).get("finished_at") or (last or {}).get("started_at"),
            "error": (last or {}).get("error") if (last or {}).get("status") == "failed" else None,
            "running": bool(last and last.get("status") in ("running", "waiting"))}


def view():
    out = []
    for w in load():
        try:
            r = automation_result(w["source"]) if w["kind"] == "automation" else workflow_result(w["source"])
        except Exception as exc:  # noqa: BLE001 - a broken source must not hide the others
            r = {"error": str(exc)[:200]}
        out.append({**w, **r, "title": w.get("title") or r.get("name") or "Widget"})
    return {"widgets": out}


def sources():
    from app.services import automations
    from app.workflows import store
    items = [{"kind": "automation", "source": a["id"], "name": a["name"]} for a in automations.load()["automations"]]
    items += [{"kind": "workflow", "source": w["id"], "name": w["name"]}
              for w in store.q("SELECT id, name FROM workflows ORDER BY name")]
    return items


# ---- API ----------------------------------------------------------------------------------

def _authorize(request: Request):
    from app.services.model_operations import authorize
    return authorize(request)


router = APIRouter(prefix="/api/v1/widgets", tags=["widgets"], dependencies=[Depends(_authorize)])


@router.get("")
async def get_widgets():
    return {**view(), "sources": sources()}


class WidgetBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    kind: str = Field(pattern=r"^(automation|workflow)$")
    source: str = Field(min_length=1, max_length=64)
    title: str | None = Field(default=None, max_length=80)
    size: str = Field(default="normal", pattern=r"^(normal|wide)$")


@router.post("")
async def add_widget(body: WidgetBody):
    items = load()
    if len(items) >= MAX_WIDGETS:
        raise HTTPException(409, f"At most {MAX_WIDGETS} widgets")
    if not any(s["kind"] == body.kind and s["source"] == body.source for s in sources()):
        raise HTTPException(404, "No such automation or workflow")
    items.append({"id": uuid.uuid4().hex[:10], **body.model_dump()})
    save(items)
    return {**view(), "sources": sources()}


class PatchBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    title: str | None = Field(default=None, max_length=80)
    size: str | None = Field(default=None, pattern=r"^(normal|wide)$")
    move: int | None = Field(default=None, ge=-1, le=1)


@router.patch("/{wid}")
async def patch_widget(wid: str, body: PatchBody):
    items = load()
    i = next((n for n, w in enumerate(items) if w["id"] == wid), None)
    if i is None:
        raise HTTPException(404, "No such widget")
    if body.title is not None:
        items[i]["title"] = body.title.strip() or None
    if body.size:
        items[i]["size"] = body.size
    if body.move:
        j = max(0, min(len(items) - 1, i + body.move))
        items[i], items[j] = items[j], items[i]
    save(items)
    return view()


@router.delete("/{wid}")
async def delete_widget(wid: str):
    save([w for w in load() if w["id"] != wid])
    return view()


@router.post("/{wid}/run")
async def run_widget(wid: str, request: Request):
    w = next((x for x in load() if x["id"] == wid), None)
    if not w:
        raise HTTPException(404, "No such widget")
    from app.services.automations import who
    by = who(request)
    if w["kind"] == "automation":
        from app.services import automations
        a = automations.get(w["source"])
        if not a:
            raise HTTPException(404, "The automation is gone")
        if w["source"] in automations._running:
            raise HTTPException(409, "It is already running")
        automations.fire(a, {"title": "Run from the Hub"}, "manual", by, check=False)
    else:
        from app.workflows.engine import engine
        try:
            engine.start_run(w["source"], "manual", {}, by)
        except Exception as exc:  # noqa: BLE001
            raise HTTPException(409, str(exc)[:200])
    return view()
