"""One inbox for everything that waits for you: agent steps (and their
drafts), workflow approvals and settings changes asked for in a chat.
Each kind keeps its own decision endpoint; this only gathers them."""
from fastapi import APIRouter, Depends

from app.services.model_operations import authorize

router = APIRouter(prefix="/api/v1/inbox", tags=["inbox"], dependencies=[Depends(authorize)])


def items():
    out = []
    try:
        from app.agents import store as astore
        names = {a["id"]: a["name"] for a in astore.list_agents()}
        for a in astore.list_approvals("pending"):
            t = astore.get_task(a["task_id"])
            out.append({**a, "kind": "agent", "agent_name": names.get(a["agent_id"], a["agent_id"]),
                        "task_title": t["title"] if t else None})
    except Exception:  # noqa: BLE001
        pass
    try:
        from app.workflows import store as wstore
        for a in wstore.q("SELECT a.*, w.name AS workflow_name FROM approvals a LEFT JOIN workflows w "
                          "ON w.id=a.workflow_id WHERE a.status='pending' ORDER BY a.created_at DESC LIMIT 200"):
            out.append({**a, "kind": "workflow"})
    except Exception:  # noqa: BLE001
        pass
    try:
        from app.services import configurator
        out += [{**e, "kind": "settings"} for e in configurator.history() if e["status"] == "pending"]
    except Exception:  # noqa: BLE001
        pass
    out.sort(key=lambda x: x.get("created_at") or "", reverse=True)
    return out


@router.get("")
async def inbox():
    data = items()
    counts = {}
    for i in data:
        counts[i["kind"]] = counts.get(i["kind"], 0) + 1
    return {"items": data, "counts": counts, "total": len(data)}
