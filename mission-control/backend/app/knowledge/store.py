"""166A/E: collections, documents and chunks (data/knowledge.sqlite3).

Full text search uses SQLite FTS5 (BM25). Vectors are float32 blobs;
search loads them into one contiguous matrix per collection and scores
with Apple Accelerate (cblas_sgemv) when available, pure Python
otherwise. No extra Python packages needed.
"""
import array
import ctypes
import ctypes.util
import json
import math
import os
import re
import sqlite3
import threading
import uuid
from datetime import datetime, timezone

from app.core.config import DATA_DIR

DB_PATH = DATA_DIR / "knowledge.sqlite3"
_lock = threading.RLock()
_conn = None
_conn_path = None
FTS = True

SCHEMA = """
CREATE TABLE IF NOT EXISTS collections (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    description TEXT NOT NULL DEFAULT '',
    embedding_model TEXT,
    dims INTEGER,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS documents (
    id TEXT PRIMARY KEY,
    collection_id TEXT NOT NULL,
    source_type TEXT NOT NULL,
    source TEXT NOT NULL,
    title TEXT NOT NULL,
    sha256 TEXT,
    size INTEGER NOT NULL DEFAULT 0,
    chunks INTEGER NOT NULL DEFAULT 0,
    status TEXT NOT NULL DEFAULT 'ready',
    error TEXT,
    meta_json TEXT NOT NULL DEFAULT '{}',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS documents_collection ON documents(collection_id, source);
CREATE TABLE IF NOT EXISTS chunks (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    document_id TEXT NOT NULL,
    collection_id TEXT NOT NULL,
    ord INTEGER NOT NULL,
    text TEXT NOT NULL,
    heading TEXT,
    start_line INTEGER,
    end_line INTEGER,
    vector BLOB
);
CREATE INDEX IF NOT EXISTS chunks_doc ON chunks(document_id);
CREATE INDEX IF NOT EXISTS chunks_collection ON chunks(collection_id);
CREATE TABLE IF NOT EXISTS jobs (
    id TEXT PRIMARY KEY,
    collection_id TEXT NOT NULL,
    kind TEXT NOT NULL,
    source TEXT NOT NULL,
    status TEXT NOT NULL,
    total INTEGER NOT NULL DEFAULT 0,
    done INTEGER NOT NULL DEFAULT 0,
    errors INTEGER NOT NULL DEFAULT 0,
    message TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
"""

FTS_SCHEMA = """
CREATE VIRTUAL TABLE IF NOT EXISTS chunks_fts USING fts5(
    text, heading, content='chunks', content_rowid='id',
    tokenize='unicode61 remove_diacritics 2');
CREATE TRIGGER IF NOT EXISTS chunks_ai AFTER INSERT ON chunks BEGIN
  INSERT INTO chunks_fts(rowid, text, heading) VALUES (new.id, new.text, new.heading);
END;
CREATE TRIGGER IF NOT EXISTS chunks_ad AFTER DELETE ON chunks BEGIN
  INSERT INTO chunks_fts(chunks_fts, rowid, text, heading)
  VALUES ('delete', old.id, old.text, old.heading);
END;
"""


def now():
    return datetime.now(timezone.utc).isoformat()


def new_id():
    return uuid.uuid4().hex[:16]


def db():
    global _conn, _conn_path, FTS
    with _lock:
        if _conn is None or _conn_path != DB_PATH:
            DB_PATH.parent.mkdir(parents=True, exist_ok=True)
            _conn = sqlite3.connect(DB_PATH, check_same_thread=False, isolation_level=None)
            _conn.row_factory = sqlite3.Row
            _conn.execute("PRAGMA journal_mode=WAL")
            _conn.executescript(SCHEMA)
            try:
                _conn.executescript(FTS_SCHEMA)
                FTS = True
            except sqlite3.OperationalError:
                FTS = False
            cols = {r[1] for r in _conn.execute("PRAGMA table_info(collections)")}
            if "agents_json" not in cols:
                # which agents may search the collection (NULL = every agent)
                _conn.execute("ALTER TABLE collections ADD COLUMN agents_json TEXT")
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
    VECTORS.clear()


def q(sql, args=()):
    with _lock:
        out = []
        for r in db().execute(sql, args).fetchall():
            d = dict(r)
            if "meta_json" in d:
                d["meta"] = json.loads(d.pop("meta_json") or "{}")
            if "agents_json" in d:
                raw = d.pop("agents_json")
                d["agents"] = json.loads(raw) if raw else None
            d.pop("vector", None)
            out.append(d)
        return out


def q1(sql, args=()):
    r = q(sql, args)
    return r[0] if r else None


def ex(sql, args=()):
    with _lock:
        return db().execute(sql, args)


def tx(fn):
    with _lock:
        c = db()
        c.execute("BEGIN")
        try:
            out = fn(c)
            c.execute("COMMIT")
            return out
        except BaseException:
            c.execute("ROLLBACK")
            raise


# ---- collections / documents ------------------------------------------------

def get_collection(cid):
    return q1("SELECT * FROM collections WHERE id=?", (cid,))


def list_collections():
    return q("SELECT c.*, (SELECT COUNT(*) FROM documents d WHERE d.collection_id=c.id) AS documents,"
             " (SELECT COUNT(*) FROM chunks k WHERE k.collection_id=c.id) AS chunks,"
             " (SELECT COUNT(*) FROM chunks k WHERE k.collection_id=c.id AND k.vector IS NOT NULL) AS embedded"
             " FROM collections c ORDER BY name")


def collections_for_agent(agent_id):
    """Collections an agent may search: those open to every agent plus the
    ones you shared with this agent."""
    return [c for c in list_collections() if c.get("agents") is None or agent_id in c["agents"]]


def set_collection_agents(cid, agents):
    ex("UPDATE collections SET agents_json=?, updated_at=? WHERE id=?",
       (None if agents is None else json.dumps(sorted(set(agents))), now(), cid))


def find_document(cid, source):
    return q1("SELECT * FROM documents WHERE collection_id=? AND source=?", (cid, source))


def delete_document(doc_id):
    doc = q1("SELECT collection_id FROM documents WHERE id=?", (doc_id,))

    def run(c):
        c.execute("DELETE FROM chunks WHERE document_id=?", (doc_id,))
        c.execute("DELETE FROM documents WHERE id=?", (doc_id,))
    tx(run)
    if doc:
        VECTORS.pop(doc["collection_id"], None)


def save_document(cid, source_type, source, title, sha, size, chunks, vectors, meta=None):
    """Replace a document and its chunks atomically. chunks: list of dicts."""
    old = find_document(cid, source)
    doc_id = old["id"] if old else new_id()

    def run(c):
        c.execute("DELETE FROM chunks WHERE document_id=?", (doc_id,))
        c.execute("DELETE FROM documents WHERE id=?", (doc_id,))
        c.execute("INSERT INTO documents (id, collection_id, source_type, source, title, sha256,"
                  " size, chunks, status, meta_json, created_at, updated_at)"
                  " VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                  (doc_id, cid, source_type, source, title, sha, size, len(chunks), "ready",
                   json.dumps(meta or {}), old["created_at"] if old else now(), now()))
        for i, ch in enumerate(chunks):
            vec = vectors[i] if vectors else None
            c.execute("INSERT INTO chunks (document_id, collection_id, ord, text, heading,"
                      " start_line, end_line, vector) VALUES (?,?,?,?,?,?,?,?)",
                      (doc_id, cid, i, ch["text"], ch.get("heading"), ch.get("start_line"),
                       ch.get("end_line"), pack(vec) if vec else None))
        c.execute("UPDATE collections SET updated_at=? WHERE id=?", (now(), cid))
    tx(run)
    VECTORS.pop(cid, None)
    return doc_id


# ---- vectors -----------------------------------------------------------------

def use_embedding_model(cid, model):
    """Vectors of different models cannot be compared, even with the same
    size: when the model changes, the old ones are dropped."""
    def run(c):
        c.execute("UPDATE chunks SET vector=NULL WHERE collection_id=? AND vector IS NOT NULL", (cid,))
        c.execute("UPDATE collections SET embedding_model=?, dims=NULL WHERE id=?", (model, cid))
    if (get_collection(cid) or {}).get("embedding_model") != model:
        tx(run)
        VECTORS.pop(cid, None)


def normalize(vec):
    n = math.sqrt(sum(x * x for x in vec)) or 1.0
    return [x / n for x in vec]


def pack(vec):
    return array.array("f", normalize(vec)).tobytes()


VECTORS = {}  # collection_id -> (dims, ids array, matrix array('f'))


def load_matrix(cid):
    if cid in VECTORS:
        return VECTORS[cid]
    with _lock:
        rows = db().execute("SELECT id, vector FROM chunks WHERE collection_id=? AND vector IS NOT NULL",
                            (cid,)).fetchall()
    ids, mat, dims = array.array("q"), array.array("f"), None
    for r in rows:
        v = array.array("f")
        v.frombytes(r["vector"])
        if dims is None:
            dims = len(v)
        if len(v) != dims:
            continue
        ids.append(r["id"])
        mat.extend(v)
    VECTORS[cid] = (dims, ids, mat)
    return VECTORS[cid]


def _accelerate():
    for path in ("/System/Library/Frameworks/Accelerate.framework/Accelerate",
                 ctypes.util.find_library("cblas") or "", ctypes.util.find_library("openblas") or ""):
        if not path:
            continue
        try:
            lib = ctypes.CDLL(path)
            fn = lib.cblas_sgemv
            fn.restype = None
            return fn
        except (OSError, AttributeError):
            continue
    return None


SGEMV = _accelerate()


def dot_all(mat, dims, query):
    """Scores of every row of mat (n x dims, normalized) against query."""
    n = len(mat) // dims if dims else 0
    if n == 0:
        return []
    q = array.array("f", normalize(query))
    if SGEMV is not None:
        out = (ctypes.c_float * n)()
        mbuf = (ctypes.c_float * len(mat)).from_buffer(mat)
        qbuf = (ctypes.c_float * dims).from_buffer(q)
        # CblasRowMajor=101, CblasNoTrans=111
        SGEMV(101, 111, n, dims, ctypes.c_float(1.0), mbuf, dims, qbuf, 1,
              ctypes.c_float(0.0), out, 1)
        return list(out)
    return [sum(a * b for a, b in zip(mat[i * dims:(i + 1) * dims], q)) for i in range(n)]


def vector_search(cid, query_vec, k=40):
    dims, ids, mat = load_matrix(cid)
    if not dims or len(query_vec) != dims:
        return []
    scores = dot_all(mat, dims, query_vec)
    best = sorted(range(len(scores)), key=lambda i: -scores[i])[:k]
    return [(ids[i], scores[i]) for i in best]


WORD = re.compile(r"\w{2,}", re.UNICODE)


def fts_search(cids, query, k=40):
    words = WORD.findall(query.lower())[:30]
    if not words:
        return []
    marks = ",".join("?" * len(cids))
    if FTS:
        match = " OR ".join('"' + w.replace('"', "") + '"' for w in words)
        with _lock:
            rows = db().execute(
                f"SELECT c.id, bm25(chunks_fts) AS score FROM chunks_fts JOIN chunks c ON c.id=chunks_fts.rowid"
                f" WHERE chunks_fts MATCH ? AND c.collection_id IN ({marks}) ORDER BY score LIMIT ?",
                (match, *cids, k)).fetchall()
        return [(r["id"], -r["score"]) for r in rows]
    like = " OR ".join("lower(text) LIKE ?" for _ in words)
    with _lock:
        rows = db().execute(f"SELECT id, text FROM chunks WHERE collection_id IN ({marks}) AND ({like}) LIMIT 2000",
                            (*cids, *[f"%{w}%" for w in words])).fetchall()
    scored = [(r["id"], sum(r["text"].lower().count(w) for w in words)) for r in rows]
    return sorted(scored, key=lambda x: -x[1])[:k]


def chunks_by_id(ids):
    if not ids:
        return {}
    marks = ",".join("?" * len(ids))
    rows = q(f"SELECT k.id, k.text, k.heading, k.start_line, k.end_line, k.collection_id,"
             f" d.id AS document_id, d.title, d.source, d.source_type FROM chunks k"
             f" JOIN documents d ON d.id=k.document_id WHERE k.id IN ({marks})", ids)
    return {r["id"]: r for r in rows}
