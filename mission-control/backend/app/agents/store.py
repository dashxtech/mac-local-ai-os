"""165A/165E: agent registry, persistent task queue, steps, approvals,
agent messages and evaluations (data/agents.sqlite3)."""
import json
import os
import sqlite3
import threading
import uuid
from datetime import datetime, timezone

from app.core.config import DATA_DIR

DB_PATH = DATA_DIR / "agents.sqlite3"
_lock = threading.RLock()
_conn = None
_conn_path = None

TERMINAL = ("completed", "failed", "cancelled")
ACTIVE = ("queued", "running", "waiting_approval", "waiting_children")

SCHEMA = """
CREATE TABLE IF NOT EXISTS agents (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    kind TEXT NOT NULL DEFAULT 'worker',
    role TEXT NOT NULL DEFAULT '',
    description TEXT NOT NULL DEFAULT '',
    instructions TEXT NOT NULL DEFAULT '',
    provider TEXT NOT NULL DEFAULT 'splash',
    model TEXT,
    temperature REAL NOT NULL DEFAULT 0.3,
    max_tokens INTEGER NOT NULL DEFAULT 4096,
    reasoning TEXT NOT NULL DEFAULT 'auto',
    tools_json TEXT NOT NULL DEFAULT '[]',
    allowed_hosts_json TEXT NOT NULL DEFAULT '[]',
    fallbacks_json TEXT NOT NULL DEFAULT '[]',
    workspace TEXT NOT NULL DEFAULT '',
    max_steps INTEGER NOT NULL DEFAULT 20,
    max_seconds INTEGER NOT NULL DEFAULT 1800,
    token_budget INTEGER NOT NULL DEFAULT 200000,
    approval_mode TEXT NOT NULL DEFAULT 'dangerous',
    network INTEGER NOT NULL DEFAULT 0,
    enabled INTEGER NOT NULL DEFAULT 1,
    paused INTEGER NOT NULL DEFAULT 0,
    memory TEXT NOT NULL DEFAULT '',
    builtin INTEGER NOT NULL DEFAULT 0,
    max_children INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS tasks (
    id TEXT PRIMARY KEY,
    agent_id TEXT NOT NULL,
    parent_id TEXT,
    title TEXT NOT NULL,
    input TEXT NOT NULL,
    status TEXT NOT NULL,
    priority INTEGER NOT NULL DEFAULT 0,
    workspace TEXT NOT NULL DEFAULT '',
    result TEXT,
    error TEXT,
    transcript_json TEXT NOT NULL DEFAULT '[]',
    pending_json TEXT,
    steps INTEGER NOT NULL DEFAULT 0,
    tokens_in INTEGER NOT NULL DEFAULT 0,
    tokens_out INTEGER NOT NULL DEFAULT 0,
    cost_usd REAL NOT NULL DEFAULT 0,
    run_seconds REAL NOT NULL DEFAULT 0,
    attempts INTEGER NOT NULL DEFAULT 0,
    tag TEXT,
    created_by TEXT,
    created_at TEXT NOT NULL,
    started_at TEXT,
    finished_at TEXT,
    updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS tasks_status ON tasks(status, priority, created_at);
CREATE INDEX IF NOT EXISTS tasks_parent ON tasks(parent_id);
CREATE TABLE IF NOT EXISTS steps (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    task_id TEXT NOT NULL,
    kind TEXT NOT NULL,
    content_json TEXT NOT NULL,
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS steps_task ON steps(task_id, id);
CREATE TABLE IF NOT EXISTS approvals (
    id TEXT PRIMARY KEY,
    task_id TEXT NOT NULL,
    agent_id TEXT NOT NULL,
    tool TEXT NOT NULL,
    args_json TEXT NOT NULL,
    reason TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'pending',
    note TEXT,
    decided_by TEXT,
    decided_at TEXT,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS messages (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    from_agent TEXT NOT NULL,
    to_agent TEXT NOT NULL,
    task_id TEXT,
    content TEXT NOT NULL,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS evaluations (
    id TEXT PRIMARY KEY,
    agent_id TEXT NOT NULL,
    cases_json TEXT NOT NULL,
    task_ids_json TEXT NOT NULL,
    created_at TEXT NOT NULL
);
"""

JSON_FIELDS = {"tools_json": "tools", "allowed_hosts_json": "allowed_hosts", "fallbacks_json": "fallbacks",
               "transcript_json": "transcript", "pending_json": "pending",
               "args_json": "args", "content_json": "content",
               "cases_json": "cases", "task_ids_json": "task_ids"}
BOOL_FIELDS = {"enabled", "paused", "builtin", "network"}


def now():
    return datetime.now(timezone.utc).isoformat()


def new_id():
    return uuid.uuid4().hex[:16]


def db():
    global _conn, _conn_path
    with _lock:
        if _conn is None or _conn_path != DB_PATH:
            DB_PATH.parent.mkdir(parents=True, exist_ok=True)
            _conn = sqlite3.connect(DB_PATH, check_same_thread=False,
                                    isolation_level=None)
            _conn.row_factory = sqlite3.Row
            _conn.execute("PRAGMA journal_mode=WAL")
            _conn.executescript(SCHEMA)
            cols = {r[1] for r in _conn.execute("PRAGMA table_info(agents)")}
            if "max_children" not in cols:  # 172: added column
                _conn.execute("ALTER TABLE agents ADD COLUMN max_children "
                              "INTEGER NOT NULL DEFAULT 0")
            if "fallbacks_json" not in cols:  # 172: backup engines per agent
                _conn.execute("ALTER TABLE agents ADD COLUMN fallbacks_json "
                              "TEXT NOT NULL DEFAULT '[]'")
            tcols = {r[1] for r in _conn.execute("PRAGMA table_info(tasks)")}
            if "masking" not in tcols:  # 172: secret masking choice per task
                _conn.execute("ALTER TABLE tasks ADD COLUMN masking TEXT")
            if "origin" not in tcols:  # Mac control: where the user started it (mac, remote)
                _conn.execute("ALTER TABLE tasks ADD COLUMN origin TEXT")
            TABLE_COLUMNS.clear()
            _conn_path = DB_PATH
            try:
                os.chmod(DB_PATH, 0o600)
            except OSError:
                pass
        return _conn


def close():
    global _conn
    with _lock:
        if _conn is not None:
            _conn.close()
            _conn = None


def row(r):
    if r is None:
        return None
    out = {}
    for k in r.keys():
        v = r[k]
        if k in JSON_FIELDS:
            out[JSON_FIELDS[k]] = json.loads(v) if v else None
        elif k in BOOL_FIELDS:
            out[k] = bool(v)
        else:
            out[k] = v
    return out


def q(sql, args=()):
    with _lock:
        return [row(r) for r in db().execute(sql, args).fetchall()]


def q1(sql, args=()):
    with _lock:
        return row(db().execute(sql, args).fetchone())


def ex(sql, args=()):
    with _lock:
        return db().execute(sql, args)


TABLE_COLUMNS = {}


def _encode(fields, table=None):
    out = {}
    rev = {v: k for k, v in JSON_FIELDS.items()}
    if table:
        if table not in TABLE_COLUMNS:
            TABLE_COLUMNS[table] = {r[1] for r in db().execute(f"PRAGMA table_info({table})")}
        rev = {k: v for k, v in rev.items() if v in TABLE_COLUMNS[table]}
    for k, v in fields.items():
        if k in rev:
            out[rev[k]] = None if v is None else json.dumps(v)
        elif k in BOOL_FIELDS:
            out[k] = int(bool(v))
        else:
            out[k] = v
    return out


def insert(table, fields):
    f = _encode(fields, table)
    cols = ",".join(f)
    ex(f"INSERT INTO {table} ({cols}) VALUES ({','.join('?' * len(f))})",
       tuple(f.values()))


def update(table, key, fields, where_extra="", extra_args=()):
    f = _encode(fields, table)
    sets = ",".join(f"{k}=?" for k in f)
    cur = ex(f"UPDATE {table} SET {sets} WHERE id=? {where_extra}",
             (*f.values(), key, *extra_args))
    return cur.rowcount


# ---- agents ------------------------------------------------------------------

def get_agent(agent_id):
    return q1("SELECT * FROM agents WHERE id=?", (agent_id,))


def list_agents():
    return q("SELECT * FROM agents ORDER BY builtin DESC, name")


def save_agent(agent):
    agent = dict(agent, updated_at=now())
    if get_agent(agent["id"]):
        update("agents", agent["id"], {k: v for k, v in agent.items() if k != "id"})
    else:
        agent.setdefault("created_at", now())
        insert("agents", agent)
    return get_agent(agent["id"])


# ---- tasks -------------------------------------------------------------------

def get_task(task_id):
    return q1("SELECT * FROM tasks WHERE id=?", (task_id,))


def create_task(agent_id, input_text, title=None, parent_id=None,
                workspace="", priority=0, tag=None, created_by=None, masking=None, origin=None):
    task = {
        "id": new_id(), "agent_id": agent_id, "parent_id": parent_id,
        "title": (title or input_text.strip().splitlines()[0] if input_text.strip() else "Task")[:120],
        "input": input_text, "status": "queued", "priority": priority,
        "workspace": workspace, "transcript": [], "tag": tag,
        "created_by": created_by, "created_at": now(), "updated_at": now(),
    }
    if masking in ("off", "full"):
        task["masking"] = masking
    if origin in ("mac", "remote"):
        task["origin"] = origin
    insert("tasks", task)
    return get_task(task["id"])


def set_task(task_id, **fields):
    fields["updated_at"] = now()
    update("tasks", task_id, fields)
    return get_task(task_id)


def claim_next(skip_agents=()):
    """Atomically move the best queued task to running."""
    with _lock:
        rows = q("SELECT t.id, t.agent_id FROM tasks t JOIN agents a ON a.id=t.agent_id "
                 "WHERE t.status='queued' AND a.enabled=1 AND a.paused=0 "
                 "ORDER BY t.priority DESC, t.created_at LIMIT 50")
        for r in rows:
            if r["agent_id"] in skip_agents:
                continue
            n = update("tasks", r["id"], {"status": "running", "updated_at": now()},
                       "AND status='queued'")
            if n:
                t = get_task(r["id"])
                if not t["started_at"]:
                    set_task(t["id"], started_at=now())
                return get_task(r["id"])
    return None


def list_tasks(status=None, agent_id=None, parent_id=None, tag=None, limit=100):
    sql, args = "SELECT * FROM tasks WHERE 1=1", []
    if status:
        sql += f" AND status IN ({','.join('?' * len(status))})"
        args += list(status)
    if agent_id:
        sql += " AND agent_id=?"
        args.append(agent_id)
    if parent_id:
        sql += " AND parent_id=?"
        args.append(parent_id)
    if tag:
        sql += " AND tag=?"
        args.append(tag)
    sql += " ORDER BY created_at DESC LIMIT ?"
    args.append(limit)
    return q(sql, args)


def job_totals(root_id):
    """Steps, tokens and cost of a whole job: the task and every task it handed
    work to (so a team job can be compared with one direct Claude Code run)."""
    r = q1("""WITH RECURSIVE tree(id) AS (SELECT ? UNION ALL
              SELECT t.id FROM tasks t JOIN tree ON t.parent_id = tree.id)
              SELECT COUNT(*) AS tasks, COALESCE(SUM(steps), 0) AS steps,
                     COALESCE(SUM(tokens_in), 0) AS tokens_in, COALESCE(SUM(tokens_out), 0) AS tokens_out,
                     COALESCE(SUM(cost_usd), 0) AS cost_usd, MIN(created_at) AS started,
                     MAX(COALESCE(finished_at, updated_at)) AS last
              FROM tasks WHERE id IN tree""", (root_id,)) or {}
    return r


def children(task_id):
    return q("SELECT * FROM tasks WHERE parent_id=? ORDER BY created_at", (task_id,))


def add_step(task_id, kind, content):
    insert("steps", {"task_id": task_id, "kind": kind, "content": content,
                     "created_at": now()})


def tool_usage(since):
    """Per tool: uses, errors, average and slowest seconds, last use, agents
    (from the observation steps the runtime writes after every tool call)."""
    rows = q("""SELECT json_extract(s.content_json, '$.tool') AS tool,
                       COUNT(*) AS uses,
                       SUM(CASE WHEN json_extract(s.content_json, '$.ok') THEN 0 ELSE 1 END) AS errors,
                       AVG(json_extract(s.content_json, '$.seconds')) AS avg_seconds,
                       MAX(json_extract(s.content_json, '$.seconds')) AS max_seconds,
                       MAX(s.created_at) AS last_used,
                       GROUP_CONCAT(DISTINCT t.agent_id) AS agents
                FROM steps s LEFT JOIN tasks t ON t.id = s.task_id
                WHERE s.kind = 'observation' AND s.created_at >= ?
                  AND json_extract(s.content_json, '$.tool') IS NOT NULL
                GROUP BY tool""", (since,))
    return {r["tool"]: {"uses": r["uses"], "errors": r["errors"] or 0,
                        "avg_seconds": round(r["avg_seconds"], 2) if r["avg_seconds"] is not None else None,
                        "max_seconds": r["max_seconds"], "last_used": r["last_used"],
                        "agents": sorted(set((r["agents"] or "").split(",")) - {""})} for r in rows}


def tool_errors(tool, limit=5):
    return [{"at": r["created_at"], "text": (r["content"] or {}).get("text", "")[:300]} for r in q(
        """SELECT * FROM steps WHERE kind='observation' AND json_extract(content_json, '$.tool') = ?
           AND NOT json_extract(content_json, '$.ok') ORDER BY id DESC LIMIT ?""", (tool, limit))]


def steps(task_id, after=0):
    return q("SELECT * FROM steps WHERE task_id=? AND id>? ORDER BY id", (task_id, after))


# ---- approvals / messages ----------------------------------------------------

def create_approval(task_id, agent_id, tool, args, reason):
    a = {"id": new_id(), "task_id": task_id, "agent_id": agent_id, "tool": tool,
         "args": args, "reason": reason, "status": "pending", "created_at": now()}
    insert("approvals", a)
    return a


def get_approval(aid):
    return q1("SELECT * FROM approvals WHERE id=?", (aid,))


def list_approvals(status=None, limit=200):
    if status:
        return q("SELECT * FROM approvals WHERE status=? ORDER BY created_at DESC LIMIT ?",
                 (status, limit))
    return q("SELECT * FROM approvals ORDER BY created_at DESC LIMIT ?", (limit,))


def add_message(from_agent, to_agent, content, task_id=None):
    insert("messages", {"from_agent": from_agent, "to_agent": to_agent,
                        "task_id": task_id, "content": content, "created_at": now()})


def list_messages(agent_id=None, limit=200):
    if agent_id:
        return q("SELECT * FROM messages WHERE to_agent=? OR from_agent=? "
                 "ORDER BY id DESC LIMIT ?", (agent_id, agent_id, limit))
    return q("SELECT * FROM messages ORDER BY id DESC LIMIT ?", (limit,))
