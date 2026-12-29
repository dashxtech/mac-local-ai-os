"""166B/C/K: document ingestion (files, folders, Git repositories, URLs,
text), chunking and background indexing jobs with progress."""
import asyncio
import hashlib
import logging
import subprocess
from pathlib import Path

from app.knowledge import embed, store

log = logging.getLogger("local_ai.knowledge")

MAX_FILE = 25 * 1024 * 1024
MAX_FILES = 20_000
MAX_TEXT = 3_000_000
CODE_SUFFIXES = {".py", ".js", ".ts", ".tsx", ".jsx", ".sh", ".zsh", ".swift", ".go", ".rs",
                 ".java", ".c", ".h", ".cpp", ".hpp", ".cs", ".rb", ".php", ".sql", ".css",
                 ".scss", ".tf", ".hcl", ".kt", ".lua", ".pl", ".r", ".m"}
DOC_SUFFIXES = {".md", ".markdown", ".txt", ".rst", ".pdf", ".html", ".htm", ".csv", ".tsv",
                ".json", ".yaml", ".yml", ".xml", ".toml", ".ini", ".cfg", ".conf", ".log",
                ".adoc", ".org", ".tex"}
SKIP_DIRS = {".git", "node_modules", ".venv", "venv", "__pycache__", "dist", "build",
             ".next", ".cache", "target", ".idea", ".vscode", "DerivedData", "Pods"}
CONFIG_NAMES = {"Dockerfile", "Makefile", "README", "LICENSE", "Jenkinsfile"}


def wanted(path):
    return (path.suffix.lower() in CODE_SUFFIXES | DOC_SUFFIXES
            or path.name in CONFIG_NAMES or path.name.endswith((".cfg", ".conf")))


def chunk_text(text, size=1500, code=False):
    """Line based chunks (~size chars, small overlap) with heading and line range."""
    lines = text.splitlines()
    chunks, buf, start, heading, chars = [], [], 1, None, 0
    current_heading = None
    for n, line in enumerate(lines, 1):
        if not code and line.lstrip().startswith("#") and len(line) < 200:
            current_heading = line.strip("# ").strip()
        if not buf:
            start, heading = n, current_heading
        buf.append(line)
        chars += len(line) + 1
        if chars >= size:
            body = "\n".join(buf).strip()
            if body:
                chunks.append({"text": body, "heading": heading, "start_line": start, "end_line": n})
            keep = buf[-3:] if not code else buf[-5:]
            buf, chars = list(keep), sum(len(x) + 1 for x in keep)
            start = n - len(keep) + 1
            heading = current_heading
    body = "\n".join(buf).strip()
    if body and (not chunks or chunks[-1]["end_line"] < len(lines)):
        chunks.append({"text": body, "heading": heading, "start_line": start, "end_line": len(lines)})
    return chunks


async def text_of(name, data):
    from app.services.attachments import extract
    res = await extract(name, data, limit=MAX_TEXT)
    return res["text"]


async def index_text(cid, source_type, source, title, text, sha=None, size=0, meta=None):
    s = embed.settings()
    code = Path(title).suffix.lower() in CODE_SUFFIXES
    chunks = chunk_text(text, s["chunk_chars"], code)
    if not chunks:
        return None
    contexts = [f"{title}\n{c.get('heading') or ''}\n{c['text']}" for c in chunks]
    model = embed.model_name()
    try:
        vectors = await embed.embed(contexts)
    except embed.EmbeddingError as exc:
        # keyword search works right away; "Embed" adds the vectors later
        log.info("no embeddings for %s: %s", title, exc)
        vectors = None
    if vectors and embed.model_name() != model:
        vectors = None      # the model was changed meanwhile
    if vectors:
        store.use_embedding_model(cid, model)
    sha = sha or hashlib.sha256(text.encode()).hexdigest()
    doc_id = store.save_document(cid, source_type, source, title, sha, size or len(text),
                                 chunks, vectors, meta)
    if vectors:
        store.ex("UPDATE collections SET dims=? WHERE id=?", (len(vectors[0]), cid))
    return doc_id


async def index_bytes(cid, name, data, source_type="upload", source=None, meta=None):
    sha = hashlib.sha256(data).hexdigest()
    source = source or f"upload:{name}"
    old = store.find_document(cid, source)
    if old and old["sha256"] == sha and old["status"] == "ready":
        return old["id"], False
    text = await text_of(name, data)
    return await index_text(cid, source_type, source, name, text, sha, len(data), meta), True


def list_folder(root):
    root = Path(root)
    git = (root / ".git").exists()
    files = []
    if git:
        try:
            out = subprocess.run(["git", "-C", str(root), "ls-files", "-z", "--cached", "--others",
                                  "--exclude-standard"], capture_output=True, timeout=60)
            if out.returncode == 0:
                files = [root / p for p in out.stdout.decode(errors="replace").split("\0") if p]
        except (OSError, subprocess.SubprocessError):
            git = False
    if not files:
        for p in root.rglob("*"):
            if any(part in SKIP_DIRS for part in p.relative_to(root).parts):
                continue
            files.append(p)
            if len(files) > MAX_FILES * 3:
                break
    files = [p for p in files if p.is_file() and not p.is_symlink() and wanted(p)
             and p.stat().st_size <= MAX_FILE]
    return files[:MAX_FILES], git


def git_head(root):
    try:
        out = subprocess.run(["git", "-C", str(root), "rev-parse", "--short", "HEAD"],
                             capture_output=True, text=True, timeout=10)
        return out.stdout.strip() or None
    except (OSError, subprocess.SubprocessError):
        return None


# ---- background jobs ---------------------------------------------------------

JOBS = {}  # job_id -> asyncio.Task


def set_job(job_id, **fields):
    fields["updated_at"] = store.now()
    sets = ",".join(f"{k}=?" for k in fields)
    store.ex(f"UPDATE jobs SET {sets} WHERE id=?", (*fields.values(), job_id))


def new_job(cid, kind, source):
    jid = store.new_id()
    store.ex("INSERT INTO jobs (id, collection_id, kind, source, status, created_at, updated_at)"
             " VALUES (?,?,?,?,?,?,?)", (jid, cid, kind, source, "queued", store.now(), store.now()))
    return jid


async def run_folder(job_id, cid, root):
    """Index a folder or Git repository; unchanged files are skipped,
    removed files are dropped from the collection (re-index = sync)."""
    root = Path(root)
    try:
        files, git = await asyncio.to_thread(list_folder, root)
        set_job(job_id, status="running", total=len(files))
        head = git_head(root) if git else None
        seen = set()
        done = errors = 0
        for p in files:
            source = str(p)
            seen.add(source)
            try:
                data = await asyncio.to_thread(p.read_bytes)
                meta = {"root": str(root), "path": str(p.relative_to(root)), "git_commit": head}
                await index_bytes(cid, str(p.relative_to(root)), data, "git" if git else "file",
                                  source, meta)
            except Exception as exc:  # noqa: BLE001
                errors += 1
                log.info("skip %s: %s", p, exc)
            done += 1
            if done % 10 == 0:
                set_job(job_id, done=done, errors=errors)
        prefix = str(root).rstrip("/") + "/"
        for d in store.q("SELECT id, source FROM documents WHERE collection_id=? AND source LIKE ?",
                         (cid, prefix + "%")):
            if d["source"] not in seen:
                store.delete_document(d["id"])
        set_job(job_id, status="completed", done=done, errors=errors,
                message=f"{done - errors} files indexed" + (f", git {head}" if head else ""))
    except asyncio.CancelledError:
        set_job(job_id, status="cancelled")
        raise
    except Exception as exc:  # noqa: BLE001
        log.exception("index job failed")
        set_job(job_id, status="failed", message=str(exc)[:500])


def start_folder_job(cid, root):
    jid = new_job(cid, "folder", str(root))
    JOBS[jid] = asyncio.create_task(run_folder(jid, cid, root))
    JOBS[jid].add_done_callback(lambda _: JOBS.pop(jid, None))
    return jid


async def reembed(job_id, cid):
    """Compute the missing vectors, or all of them after the model changed."""
    model = embed.model_name()
    try:
        if model is None:
            raise embed.EmbeddingError("No embedding model configured")
        store.use_embedding_model(cid, model)
        rows = store.q("SELECT c.id, c.text, c.heading, d.title FROM chunks c JOIN documents d ON d.id=c.document_id"
                       " WHERE c.collection_id=? AND c.vector IS NULL", (cid,))
        set_job(job_id, status="running", total=len(rows))
        for i in range(0, len(rows), 64):
            part = rows[i:i + 64]
            vecs = await embed.embed([f"{r['title']}\n{r.get('heading') or ''}\n{r['text']}" for r in part])
            if embed.model_name() != model or not vecs:
                raise embed.EmbeddingError("Stopped: the embedding model was changed")
            for r, v in zip(part, vecs):
                store.ex("UPDATE chunks SET vector=? WHERE id=?", (store.pack(v), r["id"]))
            store.ex("UPDATE collections SET dims=? WHERE id=?", (len(vecs[0]), cid))
            set_job(job_id, done=i + len(part))
        set_job(job_id, status="completed", message=f"{len(rows)} chunks embedded")
    except asyncio.CancelledError:
        set_job(job_id, status="cancelled")
        raise
    except Exception as exc:  # noqa: BLE001
        set_job(job_id, status="failed", message=str(exc)[:500])
    finally:
        store.VECTORS.pop(cid, None)


def start_reembed(cids):
    """One job per collection, one after another so the engine is not flooded."""
    jids = [new_job(cid, "reembed", embed.model_name()) for cid in cids]

    async def run():
        for i, (jid, cid) in enumerate(zip(jids, cids)):
            try:
                await reembed(jid, cid)
            except asyncio.CancelledError:
                for rest in jids[i + 1:]:
                    set_job(rest, status="cancelled")
                raise
    task = asyncio.create_task(run())
    for jid in jids:
        JOBS[jid] = task
    task.add_done_callback(lambda _: [JOBS.pop(j, None) for j in jids])
    return jids


def start_reembed_all():
    """Collections without vectors of the current model. Returns how many."""
    model = embed.model_name()
    cids = [c["id"] for c in store.list_collections()
            if c["chunks"] and (c["embedded"] < c["chunks"] or c["embedding_model"] != model)]
    if cids:
        start_reembed(cids)
    return len(cids)


def recover_jobs():
    store.ex("UPDATE jobs SET status='interrupted', updated_at=? WHERE status IN ('queued','running')",
             (store.now(),))
