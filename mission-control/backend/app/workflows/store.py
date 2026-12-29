"""167A/I/J: workflows, versions, runs, node runs, approvals, schedules
and notifications (data/workflows.sqlite3)."""
import json
import os
import sqlite3
import threading
import uuid
from datetime import datetime, timezone

from app.core.config import DATA_DIR

DB_PATH = DATA_DIR / "workflows.sqlite3"
_lock = threading.RLock()
_conn = None
_conn_path = None

SCHEMA = """
CREATE TABLE IF NOT EXISTS workflows (
    id TEXT PRIMARY KEY, name TEXT NOT NULL, description TEXT NOT NULL DEFAULT '',
    enabled INTEGER NOT NULL DEFAULT 1, version INTEGER NOT NULL DEFAULT 1,
    next_run TEXT, created_at TEXT NOT NULL, updated_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS versions (
    workflow_id TEXT NOT NULL, version INTEGER NOT NULL, definition_json TEXT NOT NULL,
    note TEXT, created_by TEXT, created_at TEXT NOT NULL, PRIMARY KEY (workflow_id, version));
CREATE TABLE IF NOT EXISTS runs (
    id TEXT PRIMARY KEY, workflow_id TEXT NOT NULL, version INTEGER NOT NULL,
    status TEXT NOT NULL, trigger TEXT NOT NULL, input_json TEXT NOT NULL DEFAULT '{}',
    error TEXT, created_by TEXT, started_at TEXT NOT NULL, finished_at TEXT, updated_at TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS runs_wf ON runs(workflow_id, started_at);
CREATE TABLE IF NOT EXISTS node_runs (
    run_id TEXT NOT NULL, node_id TEXT NOT NULL, status TEXT NOT NULL,
    attempt INTEGER NOT NULL DEFAULT 0, output_json TEXT, error TEXT, state_json TEXT,
    started_at TEXT, finished_at TEXT, PRIMARY KEY (run_id, node_id));
CREATE TABLE IF NOT EXISTS approvals (
    id TEXT PRIMARY KEY, run_id TEXT NOT NULL, node_id TEXT NOT NULL, workflow_id TEXT NOT NULL,
    title TEXT NOT NULL, details TEXT NOT NULL DEFAULT '', status TEXT NOT NULL DEFAULT 'pending',
    note TEXT, decided_by TEXT, decided_at TEXT, created_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS notifications (
    id TEXT PRIMARY KEY, level TEXT NOT NULL, title TEXT NOT NULL, body TEXT NOT NULL DEFAULT '',
    source TEXT, link TEXT, read INTEGER NOT NULL DEFAULT 0, created_at TEXT NOT NULL);
"""

JSON_COLS = {"definition_json": "definition", "input_json": "input", "output_json": "output",
             "state_json": "state"}


def now():
    return datetime.now(timezone.utc).isoformat()


def new_id():
    return uuid.uuid4().hex[:16]


def db():
    global _conn, _conn_path
    with _lock:
        if _conn is None or _conn_path != DB_PATH:
            DB_PATH.parent.mkdir(parents=True, exist_ok=True)
            _conn = sqlite3.connect(DB_PATH, check_same_thread=False, isolation_level=None)
            _conn.row_factory = sqlite3.Row
            _conn.execute("PRAGMA journal_mode=WAL")
            _conn.executescript(SCHEMA)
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


def _row(r):
    d = dict(r)
    for col, key in JSON_COLS.items():
        if col in d:
            v = d.pop(col)
            d[key] = json.loads(v) if v else None
    if "enabled" in d:
        d["enabled"] = bool(d["enabled"])
    if "read" in d:
        d["read"] = bool(d["read"])
    return d


def q(sql, args=()):
    with _lock:
        return [_row(r) for r in db().execute(sql, args).fetchall()]


def q1(sql, args=()):
    r = q(sql, args)
    return r[0] if r else None


def ex(sql, args=()):
    with _lock:
        return db().execute(sql, args)


def _enc(fields):
    rev = {v: k for k, v in JSON_COLS.items()}
    out = {}
    for k, v in fields.items():
        if k in rev:
            out[rev[k]] = None if v is None else json.dumps(v)
        elif isinstance(v, bool):
            out[k] = int(v)
        else:
            out[k] = v
    return out


def insert(table, fields):
    f = _enc(fields)
    ex(f"INSERT INTO {table} ({','.join(f)}) VALUES ({','.join('?' * len(f))})", tuple(f.values()))


def update(table, where, fields):
    f = _enc(fields)
    keys = list(where)
    return ex(f"UPDATE {table} SET {','.join(k + '=?' for k in f)} WHERE "
              + " AND ".join(k + "=?" for k in keys),
              (*f.values(), *[where[k] for k in keys])).rowcount


def upsert_node(run_id, node_id, **fields):
    existing = q1("SELECT * FROM node_runs WHERE run_id=? AND node_id=?", (run_id, node_id))
    if existing:
        update("node_runs", {"run_id": run_id, "node_id": node_id}, fields)
    else:
        insert("node_runs", {"run_id": run_id, "node_id": node_id, "status": "pending", **fields})


def get_workflow(wid):
    w = q1("SELECT * FROM workflows WHERE id=?", (wid,))
    if w:
        v = q1("SELECT * FROM versions WHERE workflow_id=? AND version=?", (wid, w["version"]))
        w["definition"] = v["definition"] if v else {"nodes": [], "edges": []}
    return w


def get_version(wid, version):
    v = q1("SELECT * FROM versions WHERE workflow_id=? AND version=?", (wid, version))
    return v["definition"] if v else None


def get_run(run_id):
    return q1("SELECT * FROM runs WHERE id=?", (run_id,))


def node_runs(run_id):
    return {n["node_id"]: n for n in q("SELECT * FROM node_runs WHERE run_id=?", (run_id,))}
