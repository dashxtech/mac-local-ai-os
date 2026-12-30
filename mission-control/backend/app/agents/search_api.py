"""Web search settings for agents (Security > Web search).

GET/PUT /api/v1/security/search  provider, SearXNG address, language, safe search
POST   /api/v1/security/search/test  runs one query with the given (unsaved) settings
Admin only (everything under /api/v1/security is).
"""
import time

import httpx
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict, Field

from app.agents import intel
from app.services import audit_log
from app.services.model_operations import authorize

router = APIRouter(prefix="/api/v1/security/search", tags=["search"],
                   dependencies=[Depends(authorize)])


class SearchSettings(BaseModel):
    model_config = ConfigDict(extra="forbid")
    provider: str = "auto"
    searxng_url: str = Field("", max_length=300)
    language: str = Field("", max_length=10)
    safesearch: int = 1
    backup_api: str = Field("none", pattern=r"^(none|brave|tavily)$")


class SearchTest(SearchSettings):
    query: str = Field("Local AI OS SearXNG test", min_length=1, max_length=200)


def _keys():
    sources = {api: intel.key_source(api) for api in intel.API_KEYS}
    return {"keys": {api: bool(src) for api, src in sources.items()}, "key_sources": sources}


def _view():
    return {**intel.search_settings(), **_keys()}


@router.get("")
async def get_search():
    return _view()


class KeyBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    key: str = Field(min_length=10, max_length=200, pattern=r"^[A-Za-z0-9_\-]+$")


@router.put("/key/{api}")
async def put_key(api: str, body: KeyBody):
    """Save a search API key after one test query; it is kept in the Keychain."""
    if api not in intel.API_KEYS:
        raise HTTPException(404, "Unknown search API")
    try:
        hits = await intel.API_SEARCH[api]("weather today", 3, key=body.key.strip())
    except (intel.IntelError, httpx.HTTPError) as exc:
        raise HTTPException(422, f"{intel.API_NAMES[api]}: {exc}")
    if intel.KEY is None:
        from app.services import vault
        name = intel.API_KEYS[api]
        vault.put_secret(name, body.key.strip())
        meta = vault.load_meta()
        entry = meta.get(name, {"created_at": vault.now()})
        entry.update(masked=vault.mask(body.key.strip()), updated_at=vault.now(),
                     description=f"{intel.API_NAMES[api]} key (backup web search)")
        meta[name] = entry
        vault.save_meta(meta)
    cur = intel.search_settings()
    if cur["backup_api"] == "none":
        intel.save_search_settings({"backup_api": api})
    audit_log.record("search.key", {"api": api, "saved": True})
    return {**_view(), "tested": len(hits)}


@router.delete("/key/{api}")
async def delete_key(api: str):
    if api not in intel.API_KEYS:
        raise HTTPException(404, "Unknown search API")
    if intel.KEY is None:
        from app.services import vault
        vault.delete_secret(intel.API_KEYS[api])
        meta = vault.load_meta()
        meta.pop(intel.API_KEYS[api], None)
        vault.save_meta(meta)
    if intel.search_settings()["backup_api"] == api:
        intel.save_search_settings({"backup_api": "none"})
    audit_log.record("search.key", {"api": api, "saved": False})
    return _view()


@router.get("/openwebui")
async def from_open_webui():
    """What Open WebUI has configured, for the "Import from Open WebUI" button."""
    ow = intel.open_webui_search()
    return {"found": bool(ow), **(ow or {})}


@router.put("")
async def put_search(body: SearchSettings):
    before = intel.search_settings()
    try:
        saved = intel.save_search_settings(body.model_dump())
        saved["source"] = "saved"
        saved.update(_keys())
    except (intel.IntelError, ValueError) as exc:
        raise HTTPException(400, str(exc))
    changes = {k: v for k, v in saved.items() if k not in ("source", "keys", "key_sources") and before.get(k) != v}
    audit_log.record("search.settings", changes or {"unchanged": True})
    return saved


@router.post("/test")
async def test_search(body: SearchTest):
    data = body.model_dump()
    query = data.pop("query")
    try:
        if data["provider"] not in intel.PROVIDERS:
            raise intel.IntelError("Unknown search provider")
        data["searxng_url"] = intel.normalize_searxng_url(data["searxng_url"])
        started = time.monotonic()
        r = await intel.search(query, 5, data)
    except (intel.IntelError, httpx.HTTPError) as exc:
        return {"ok": False, "error": str(exc)}
    return {"ok": True, "provider": r["provider"], "fallback": r["fallback"],
            "results": r["results"], "ms": round((time.monotonic() - started) * 1000)}
