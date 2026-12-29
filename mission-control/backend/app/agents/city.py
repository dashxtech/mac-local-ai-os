"""168: Bot City - office layout (168B/J) and a live snapshot of Agent Runtime state
(168E-I). The frontend renders it isometrically and refreshes on runtime events."""
import json
import re
from datetime import datetime, timedelta, timezone

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict, Field

from app.agents import store
from app.agents.runtime import agent_status
from app.core.config import DATA_DIR
from app.services.model_operations import authorize

LAYOUT_FILE = DATA_DIR / "city-layout.json"
GRID = (38, 18)  # floor size in tiles (x, y)
COLORS = ("#6366f1", "#22c55e", "#ef4444", "#f59e0b", "#06b6d4", "#a855f7",
          "#ec4899", "#14b8a6", "#84cc16", "#f97316", "#3b82f6", "#e11d48")
ACCESSORIES = ("none", "headset", "cap", "glasses", "antenna", "helmet")

# Two rows of rooms along a wide main hall (y 7..9); every door opens onto the hall.
DEFAULT_ROOMS = [
    {"id": "command", "name": "Command", "kind": "office", "x": 0, "y": 0, "w": 8, "h": 7, "color": "#1b2a4a"},
    {"id": "engineering", "name": "Engineering", "kind": "office", "x": 10, "y": 0, "w": 10, "h": 7, "color": "#163a5c"},
    {"id": "research", "name": "Research", "kind": "office", "x": 22, "y": 0, "w": 8, "h": 7, "color": "#2e2a4f"},
    {"id": "lounge", "name": "Lounge", "kind": "lounge", "x": 32, "y": 0, "w": 6, "h": 7, "color": "#24391f"},
    {"id": "security", "name": "Security", "kind": "office", "x": 0, "y": 10, "w": 9, "h": 8, "color": "#3f1d2b"},
    {"id": "conference", "name": "Conference room", "kind": "conference", "x": 11, "y": 10, "w": 8, "h": 8, "color": "#3b2f1d"},
    {"id": "operations", "name": "Operations", "kind": "office", "x": 21, "y": 10, "w": 9, "h": 8, "color": "#123a33"},
]
# Layout shipped before the main hall existed: replaced automatically on load.
OLD_DEFAULT_POS = {"command": (0, 0, 8, 7), "engineering": (9, 0, 10, 7), "research": (20, 0, 8, 7),
                   "security": (0, 14, 9, 8), "operations": (19, 14, 9, 8), "conference": (10, 14, 8, 8),
                   "lounge": (0, 8, 6, 5)}
DEFAULT_ASSIGN = {"supervisor": "command", "developer": "engineering", "reviewer": "engineering",
                  "research": "research", "security": "security",
                  "network": "operations", "sysadmin": "operations", "writer": "research"}
ROOM_FOR_KIND = {"supervisor": "command"}
# 172G: a new agent moves into the office that fits its job (from its name,
# role, description and tools); when that office is full it takes a free desk
# in the emptiest office. An admin can still move it in the layout editor.
ROOM_HINTS = [
    ("security", re.compile(r"(?i)hack|pentest|security|secur|red.?team|blue.?team|exploit|vuln|cve|"
                            r"forensic|malware|soc\b|bezpiecz|audit")),
    ("engineering", re.compile(r"(?i)develop|coder|coding|program|engineer|review|\bqa\b|test|frontend|"
                               r"backend|\bcode\b|git")),
    ("operations", re.compile(r"(?i)network|sysadmin|devops|\bops\b|infra|cloud|linux|server|ssh|"
                              r"kubernetes|docker|backup|monitor")),
    ("research", re.compile(r"(?i)research|web|writer|writing|content|seo|marketing|analyst|data|"
                            r"email|post|social|news")),
]
DESKS_PER_OFFICE = 6  # the 3D office has six desks per room


def guess_room(agent, rooms):
    text = " ".join(str(agent.get(k) or "") for k in ("id", "name", "role", "description"))
    text += " " + " ".join(agent.get("tools") or [])
    for room_id, rx in ROOM_HINTS:
        if room_id in rooms and rooms[room_id]["kind"] == "office" and rx.search(text):
            return room_id
    return None

router = APIRouter(prefix="/api/v1/city", tags=["bot-city"], dependencies=[Depends(authorize)])


class Room(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: str = Field(pattern=r"^[a-z0-9][a-z0-9_-]{0,39}$")
    name: str = Field(min_length=1, max_length=40)
    kind: str = Field(default="office", pattern=r"^(office|conference|lounge)$")
    x: int = Field(ge=0, le=GRID[0] - 2)
    y: int = Field(ge=0, le=GRID[1] - 2)
    w: int = Field(ge=3, le=GRID[0])
    h: int = Field(ge=3, le=GRID[1])
    color: str = Field(default="#1e293b", pattern=r"^#[0-9a-fA-F]{6}$")


class Look(BaseModel):
    model_config = ConfigDict(extra="forbid")
    color: str = Field(pattern=r"^#[0-9a-fA-F]{6}$")
    accessory: str = Field(default="none", max_length=20)


class Layout(BaseModel):
    model_config = ConfigDict(extra="forbid")
    rooms: list[Room] = Field(min_length=1, max_length=20)
    assignments: dict[str, str] = Field(default_factory=dict)
    appearance: dict[str, Look] = Field(default_factory=dict)


def default_layout():
    return {"rooms": [dict(r) for r in DEFAULT_ROOMS], "assignments": dict(DEFAULT_ASSIGN),
            "appearance": {}}


def validate(layout):
    rooms = layout["rooms"]
    ids = [r["id"] for r in rooms]
    if len(set(ids)) != len(ids):
        raise ValueError("Room ids must be unique")
    for r in rooms:
        if r["x"] + r["w"] > GRID[0] or r["y"] + r["h"] > GRID[1]:
            raise ValueError(f"Room '{r['name']}' does not fit on the {GRID[0]}x{GRID[1]} floor")
    for i, a in enumerate(rooms):
        for b in rooms[i + 1:]:
            if (a["x"] < b["x"] + b["w"] and b["x"] < a["x"] + a["w"]
                    and a["y"] < b["y"] + b["h"] and b["y"] < a["y"] + a["h"]):
                raise ValueError(f"Rooms '{a['name']}' and '{b['name']}' overlap")
    if not any(r["kind"] == "office" for r in rooms):
        raise ValueError("At least one office room is needed")
    for agent_id, room in layout["assignments"].items():
        if room not in ids:
            raise ValueError(f"Agent '{agent_id}' is assigned to unknown room '{room}'")
    for look in layout["appearance"].values():
        if look["accessory"] not in ACCESSORIES:
            raise ValueError(f"Unknown accessory '{look['accessory']}'")


def _upgrade_old_default(data):
    rooms = data.get("rooms") or []
    pos = {r.get("id"): (r.get("x"), r.get("y"), r.get("w"), r.get("h")) for r in rooms}
    if pos == OLD_DEFAULT_POS:
        new = {r["id"]: r for r in DEFAULT_ROOMS}
        data["rooms"] = [{**r, **{k: new[r["id"]][k] for k in ("x", "y", "w", "h", "color")}} for r in rooms]
    return data


def load_layout():
    try:
        data = _upgrade_old_default(json.loads(LAYOUT_FILE.read_text()))
        layout = Layout(**data).model_dump()
        validate(layout)
        return layout
    except (OSError, ValueError, TypeError):
        return default_layout()


def save_layout(layout):
    validate(layout)
    LAYOUT_FILE.parent.mkdir(parents=True, exist_ok=True)
    tmp = LAYOUT_FILE.with_suffix(".tmp")
    tmp.write_text(json.dumps(layout, indent=2))
    tmp.replace(LAYOUT_FILE)


# ---- 168B/F: rooms, desks, placement ------------------------------------------

def desks(room):
    """Desk tiles inside a room: rows two tiles apart, keeping a one tile margin."""
    if room["kind"] != "office":
        return []
    out = []
    for y in range(room["y"] + 2, room["y"] + room["h"] - 1, 3):
        for x in range(room["x"] + 1, room["x"] + room["w"] - 1, 3):
            out.append({"x": x, "y": y})
    return out or [{"x": room["x"] + 1, "y": room["y"] + 1}]


def seats(room, n):
    """Seats around the conference table (or spots in the lounge)."""
    cx, cy = room["x"] + room["w"] / 2, room["y"] + room["h"] / 2
    ring = [(-1.6, -0.6), (1.6, -0.6), (-1.6, 0.8), (1.6, 0.8), (0, -1.8), (0, 2.0),
            (-0.8, -1.8), (0.8, 2.0), (-2.4, 0.1), (2.4, 0.1)]
    return [{"x": round(cx + dx, 2), "y": round(cy + dy, 2)} for dx, dy in ring[:max(n, 0)]]


def place(agents, layout, full=None):
    full = full or {}
    rooms = {r["id"]: r for r in layout["rooms"]}
    offices = [r for r in layout["rooms"] if r["kind"] == "office"]
    assign = layout["assignments"]
    taken = {}
    # agents with a fixed office first, so newcomers fill the free desks
    fixed = [a for a in agents if assign.get(a["id"]) in rooms]
    for a in fixed + [a for a in agents if a not in fixed]:
        room_id = assign.get(a["id"])
        if room_id not in rooms or rooms[room_id]["kind"] != "office":
            room_id = ROOM_FOR_KIND.get(a.get("kind")) or guess_room(full.get(a["id"], a), rooms)
            if room_id not in rooms or rooms[room_id]["kind"] != "office":
                room_id = None
            cap = lambda rid: min(len(desks(rooms[rid])), DESKS_PER_OFFICE)  # noqa: E731
            if room_id is None or taken.get(room_id, 0) >= cap(room_id):
                free = [r for r in offices if taken.get(r["id"], 0) < cap(r["id"])] or offices
                room_id = min(free, key=lambda r: taken.get(r["id"], 0))["id"]
        spots = desks(rooms[room_id])
        n = taken.get(room_id, 0)
        taken[room_id] = n + 1
        desk = spots[n % len(spots)]
        a["room"] = room_id
        a["desk"] = desk


def appearance(agent_id, index, layout):
    look = layout["appearance"].get(agent_id)
    if look:
        return look
    return {"color": COLORS[index % len(COLORS)], "accessory": ACCESSORIES[(index % (len(ACCESSORIES) - 1)) + 1]}


# ---- 168E/G/I: live state ----------------------------------------------------

def parse_time(s):
    try:
        return datetime.fromisoformat(s)
    except (TypeError, ValueError):
        return None


def step_summary(s):
    c = s.get("content") or {}
    kind = s["kind"]
    if kind == "action":
        return f"{c.get('tool')}: {short(c.get('thought') or json.dumps(c.get('args', {})))}"
    if kind == "observation":
        return f"{c.get('tool')} {'ok' if c.get('ok') else 'failed'}"
    if kind == "approval":
        return f"needs approval for {c.get('tool')}"
    if kind == "delegate":
        return "delegated work"
    if kind == "mac":
        return short(c.get("text"))
    if kind == "final":
        from app.agents.runtime import clean_final
        text = re.sub(r"[#*`>|_]+", " ", clean_final(c.get("text") or ""))
        return "finished: " + short(text)
    return short(c.get("text") or c.get("input") or kind)


def short(text, n=90):
    text = re.sub(r"\s+", " ", str(text or "")).strip()
    return text if len(text) <= n else text[:n - 1] + "…"


def recent_steps(limit=40):
    rows = store.q("SELECT s.id, s.task_id, s.kind, s.content_json, s.created_at, t.agent_id, t.title "
                   "FROM steps s JOIN tasks t ON t.id = s.task_id ORDER BY s.id DESC LIMIT ?", (limit,))
    out = []
    for r in rows:
        content = r.get("content")
        if not isinstance(content, dict):
            content = {}
        out.append({"id": r["id"], "task_id": r["task_id"], "agent_id": r["agent_id"],
                    "task": r["title"], "kind": r["kind"], "at": r["created_at"],
                    "text": step_summary({"kind": r["kind"], "content": content}),
                    "tool": content.get("tool")})
    return out


def collaborations(active, messages, now):
    """Agents meet in the conference room while a parent waits on delegated children,
    and briefly after one sends another a message."""
    groups = []
    for t in active:
        if t["status"] != "waiting_children":
            continue
        kids = [c for c in active if c.get("parent_id") == t["id"]]
        members = [t["agent_id"]] + [c["agent_id"] for c in kids]
        members = list(dict.fromkeys(members))
        if len(members) > 1:
            groups.append({"id": t["id"], "kind": "delegation", "title": t["title"],
                           "agents": members})
    for m in messages:
        at = parse_time(m["created_at"])
        if not at or now - at > timedelta(seconds=90):
            continue
        members = [m["from_agent"], m["to_agent"]]
        if any(set(members) <= set(g["agents"]) for g in groups):
            continue
        groups.append({"id": f"msg-{m['id']}", "kind": "message", "title": short(m["content"], 60),
                       "agents": members})
    return groups


def mac_of(agent_id):
    from app.maccontrol import control
    s = control.session
    return {"app": s.app, "doing": s.doing} if s and s.agent_id == agent_id else None


def snapshot():
    layout = load_layout()
    agents = store.list_agents()
    active = store.list_tasks(status=list(store.ACTIVE), limit=1000)
    approvals = store.list_approvals(status="pending")
    now = datetime.now(timezone.utc)
    steps = recent_steps(60)
    last_by_agent = {}
    for s in steps:
        last_by_agent.setdefault(s["agent_id"], s)
    out = []
    for i, a in enumerate(agents):
        status, task = agent_status(a, active)
        mine = [t for t in active if t["agent_id"] == a["id"]]
        out.append({
            "id": a["id"], "name": a["name"], "role": a.get("role", ""), "kind": a.get("kind"),
            "provider": a.get("provider"), "status": status,
            "task": {"id": task["id"], "title": task["title"], "status": task["status"],
                     "steps": task.get("steps", 0), "max_steps": a.get("max_steps", 20),
                     "started_at": task.get("started_at")} if task else None,
            "queue": sum(1 for t in mine if t["status"] == "queued"),
            "queued": [{"id": t["id"], "title": t["title"], "status": t["status"]}
                       for t in mine if not task or t["id"] != task["id"]][:8],
            "approvals": sum(1 for p in approvals if p["agent_id"] == a["id"]),
            "last": last_by_agent.get(a["id"]),
            # the agent controlling this Mac right now: {app, doing}
            "mac": mac_of(a["id"]),
            "look": appearance(a["id"], i, layout),
        })
    place(out, layout, {a["id"]: a for a in agents})
    groups = collaborations(active, store.list_messages(limit=30), now)
    counts = {k: sum(1 for a in out if a["status"] == k)
              for k in ("running", "waiting_approval", "waiting", "queued", "idle", "paused", "disabled")}
    return {"grid": {"w": GRID[0], "h": GRID[1]}, "layout": layout, "agents": out,
            "collaborations": groups, "activity": steps[:30], "counts": counts,
            "queue": sum(1 for t in active if t["status"] == "queued"),
            "pending_approvals": len(approvals),
            "accessories": list(ACCESSORIES), "colors": list(COLORS),
            "conference_seats": {r["id"]: seats(r, 10) for r in layout["rooms"] if r["kind"] != "office"}}


@router.get("")
async def city():
    return snapshot()


@router.get("/layout")
async def get_layout():
    return load_layout()


@router.put("/layout")
async def put_layout(body: Layout):
    layout = body.model_dump()
    try:
        save_layout(layout)
    except ValueError as exc:
        raise HTTPException(422, str(exc))
    return layout


@router.delete("/layout")
async def reset_layout():
    try:
        LAYOUT_FILE.unlink()
    except FileNotFoundError:
        pass
    return default_layout()
