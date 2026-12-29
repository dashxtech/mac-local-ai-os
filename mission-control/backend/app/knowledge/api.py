"""166: Knowledge API (/api/v1/knowledge)."""
import re
from pathlib import Path
from urllib.parse import unquote

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel, ConfigDict, Field

from app.agents import tools as agent_tools
from app.knowledge import embed, embed_engines, ingest, search, store
from app.services import audit_log
from app.services.model_operations import authorize

router = APIRouter(prefix="/api/v1/knowledge", tags=["knowledge"],
                   dependencies=[Depends(authorize)])


class CollectionBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str = Field(min_length=1, max_length=80)
    description: str = Field(default="", max_length=1000)
    # None = every agent may search it; a list = only these agents ([] = no agent)
    agents: list[str] | None = None
    set_agents: bool = False


def coll_or_404(cid):
    c = store.get_collection(cid)
    if c is None:
        raise HTTPException(404, "Collection not found")
    return c


@router.get("/collections")
async def list_collections():
    return {"collections": store.list_collections(), "settings": embed.settings(),
            "embedding_model": embed.model_name(), "fts": store.FTS,
            "embedding_error": embed.LAST["error"] if embed.enabled() else None}


@router.post("/collections", status_code=201)
async def create_collection(body: CollectionBody):
    base = re.sub(r"[^a-z0-9]+", "-", body.name.lower()).strip("-")[:40] or "collection"
    cid, n = base, 2
    while store.get_collection(cid):
        cid, n = f"{base}-{n}", n + 1
    store.ex("INSERT INTO collections (id, name, description, created_at, updated_at)"
             " VALUES (?,?,?,?,?)", (cid, body.name, body.description, store.now(), store.now()))
    if body.set_agents:
        store.set_collection_agents(cid, body.agents)
    audit_log.record("knowledge.collection_create", {"collection": cid})
    return store.get_collection(cid)


@router.put("/collections/{cid}")
async def update_collection(cid: str, body: CollectionBody):
    coll_or_404(cid)
    store.ex("UPDATE collections SET name=?, description=?, updated_at=? WHERE id=?",
             (body.name, body.description, store.now(), cid))
    if body.set_agents:
        store.set_collection_agents(cid, body.agents)
        audit_log.record("knowledge.collection_access", {"collection": cid, "agents": body.agents})
    return store.get_collection(cid)


@router.delete("/collections/{cid}", status_code=204)
async def delete_collection(cid: str):
    coll_or_404(cid)

    def run(c):
        c.execute("DELETE FROM chunks WHERE collection_id=?", (cid,))
        c.execute("DELETE FROM documents WHERE collection_id=?", (cid,))
        c.execute("DELETE FROM jobs WHERE collection_id=?", (cid,))
        c.execute("DELETE FROM collections WHERE id=?", (cid,))
    store.tx(run)
    store.VECTORS.pop(cid, None)
    audit_log.record("knowledge.collection_delete", {"collection": cid})


@router.get("/collections/{cid}/documents")
async def documents(cid: str):
    coll_or_404(cid)
    return {"documents": store.q("SELECT * FROM documents WHERE collection_id=? ORDER BY source",
                                 (cid,)),
            "jobs": store.q("SELECT * FROM jobs WHERE collection_id=? ORDER BY created_at DESC LIMIT 20",
                            (cid,))}


@router.delete("/documents/{doc_id}", status_code=204)
async def delete_document(doc_id: str):
    store.delete_document(doc_id)


@router.post("/collections/{cid}/upload", status_code=201)
async def upload(cid: str, request: Request):
    coll_or_404(cid)
    name = Path(unquote(request.headers.get("x-filename", "file.txt"))).name[:200] or "file.txt"
    data = await request.body()
    if len(data) > ingest.MAX_FILE:
        raise HTTPException(413, "File too large (max 25 MB)")
    try:
        doc_id, changed = await ingest.index_bytes(cid, name, data)
    except embed.EmbeddingError as exc:
        raise HTTPException(502, str(exc))
    if doc_id is None:
        raise HTTPException(422, "No text found")
    return {"document_id": doc_id, "changed": changed}


class TextBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    title: str = Field(min_length=1, max_length=200)
    text: str = Field(min_length=1, max_length=3_000_000)


@router.post("/collections/{cid}/text", status_code=201)
async def add_text(cid: str, body: TextBody):
    coll_or_404(cid)
    try:
        doc_id = await ingest.index_text(cid, "text", f"text:{body.title}", body.title, body.text)
    except embed.EmbeddingError as exc:
        raise HTTPException(502, str(exc))
    return {"document_id": doc_id}


class UrlBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    url: str = Field(min_length=8, max_length=2000)


@router.post("/collections/{cid}/url", status_code=201)
async def add_url(cid: str, body: UrlBody):
    coll_or_404(cid)
    try:
        text = await agent_tools.execute("http_get", {"url": body.url}, {}, "/tmp")
    except agent_tools.ToolError as exc:
        raise HTTPException(422, str(exc))
    first, _, rest = text.partition("\n")
    if not first.startswith("HTTP 2"):
        raise HTTPException(502, f"Fetch failed: {first}")
    try:
        doc_id = await ingest.index_text(cid, "url", body.url, body.url, rest)
    except embed.EmbeddingError as exc:
        raise HTTPException(502, str(exc))
    return {"document_id": doc_id}


class FolderBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    path: str = Field(min_length=1, max_length=1000)


@router.post("/collections/{cid}/folder", status_code=202)
async def add_folder(cid: str, body: FolderBody):
    """Index a folder or Git repository (re-run to sync changes)."""
    coll_or_404(cid)
    try:
        root = agent_tools.validate_workspace(body.path)
    except agent_tools.ToolError as exc:
        raise HTTPException(422, str(exc))
    jid = ingest.start_folder_job(cid, root)
    audit_log.record("knowledge.index_folder", {"collection": cid, "path": str(root)})
    return {"job_id": jid}


@router.post("/collections/{cid}/reembed", status_code=202)
async def reembed(cid: str):
    coll_or_404(cid)
    if not embed.enabled():
        raise HTTPException(409, "No embedding model configured")
    embed.reset()
    return {"job_id": ingest.start_reembed([cid])[0]}


class SearchBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    query: str = Field(min_length=1, max_length=4000)
    collections: list[str] = Field(min_length=1, max_length=20)
    k: int = Field(default=8, ge=1, le=50)
    mode: str = Field(default="hybrid", pattern="^(hybrid|lexical|semantic)$")


@router.post("/search")
async def do_search(body: SearchBody):
    try:
        hits = await search.search(body.collections, body.query, body.k, body.mode)
    except embed.EmbeddingError as exc:
        raise HTTPException(502, str(exc))
    return {"results": hits, "semantic_error": embed.LAST["error"] if embed.enabled() else None}


class SettingsBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    provider: str = Field(default="none", pattern=r"^(none|builtin|splash|conn:[a-z0-9][a-z0-9_-]{0,39})$")
    model: str = Field(default="", max_length=200)
    chunk_chars: int = Field(default=1500, ge=300, le=8000)
    top_k: int = Field(default=6, ge=1, le=30)


@router.get("/settings")
async def get_settings():
    return embed.settings()


@router.put("/settings")
async def put_settings(body: SettingsBody):
    if body.provider.startswith("conn:"):
        from app.services.connections import get_provider
        p = get_provider(body.provider)
        if p is None:
            raise HTTPException(422, "Unknown connection")
        if not p.local:
            raise HTTPException(422, "Embeddings must use a local provider")
    result = await embed_engines.apply(body.model_dump())
    audit_log.record("knowledge.settings", {"provider": body.provider, "model": body.model})
    return {**embed.settings(), **result}


@router.get("/embedding-engines")
async def embedding_engines():
    """Local engines, their embedding models and what is missing."""
    return {"engines": await embed_engines.listing()}


class DownloadBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    provider: str = Field(pattern=r"^(builtin|conn:[a-z0-9][a-z0-9_-]{0,39})$")


@router.post("/embedding-engines/download", status_code=202)
async def download_embedding_model(body: DownloadBody, request: Request):
    if (getattr(request.state, "principal", None) or {}).get("role", "admin") != "admin":
        raise HTTPException(403, "Only an admin can download models")
    return await embed_engines.start_download(body.provider)


@router.get("/jobs/{job_id}")
async def job(job_id: str):
    j = store.q1("SELECT * FROM jobs WHERE id=?", (job_id,))
    if j is None:
        raise HTTPException(404, "Job not found")
    return j


@router.post("/jobs/{job_id}/cancel")
async def cancel_job(job_id: str):
    t = ingest.JOBS.get(job_id)
    if t:
        t.cancel()
    return {"ok": bool(t)}
