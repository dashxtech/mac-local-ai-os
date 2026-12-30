"""172: Model Router API.

POST /api/v1/ai/route          explain where an ask would go (no chat is sent)
GET  /api/v1/router/settings   routing rules + engines and their state
PUT  /api/v1/router/settings   change the rules (admin)
GET  /api/v1/router/decisions  recent automatic decisions (no prompt text)
"""
from collections import Counter

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, ConfigDict, Field

from app.services import audit_log
from app.services import router as routing
from app.services.model_operations import authorize

router = APIRouter(tags=["router"], dependencies=[Depends(authorize)])


class RouteBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    text: str = Field(min_length=1, max_length=400_000)
    # Deep: research questions go to the Supervisor team with a Reviewer
    deep: bool = False


class SettingsBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    prefer_local: bool = True
    allow_cloud_auto: bool = False
    preferences: dict[str, str] = Field(default_factory=dict)
    always_supervisor: bool | None = None


@router.post("/api/v1/ai/route")
async def explain(body: RouteBody):
    from app.services.ai_gateway import route_info
    return await route_info(body.text, deep=body.deep)


async def engines():
    from app.providers.cli import CLI_PROVIDERS
    from app.services.ai_gateway import availability, subscription_cli
    available, local_fallbacks, cloud_ids, names = await availability()
    out = []
    for pid, ok in available.items():
        fam = routing.family(pid, set(local_fallbacks))
        out.append({"id": pid, "name": names.get(pid, pid), "family": fam,
                    "available": ok,
                    "installed": pid not in CLI_PROVIDERS or CLI_PROVIDERS[pid].path() is not None,
                    "subscription_cli": subscription_cli(pid), "strength": routing.STRENGTHS[fam],
                    "fits": routing.BASE_FIT[fam]})
    return out


@router.get("/api/v1/router/settings")
async def get_settings():
    return {"settings": routing.load_settings(),
            "categories": routing.CATEGORIES,
            "engines": await engines()}


@router.put("/api/v1/router/settings")
async def put_settings(body: SettingsBody):
    prefs = {}
    for k in routing.CATEGORIES:
        v = (body.preferences.get(k) or "auto").strip()
        if v != "auto" and not (v in ("splash", "claude_code", "codex", "antigravity", "grok")
                                or v.startswith("conn:")):
            raise HTTPException(422, f"Unknown engine for {k}: {v}")
        prefs[k] = v[:60]
    unknown = set(body.preferences) - set(routing.CATEGORIES)
    if unknown:
        raise HTTPException(422, "Unknown task types: " + ", ".join(sorted(unknown)))
    saved = routing.save_settings({"prefer_local": body.prefer_local,
                                   "allow_cloud_auto": body.allow_cloud_auto,
                                   "preferences": prefs,
                                   "always_supervisor": body.always_supervisor
                                   if body.always_supervisor is not None
                                   else routing.load_settings()["always_supervisor"]})
    audit_log.record("router.settings", saved)
    return {"settings": saved}


@router.get("/api/v1/router/decisions")
async def get_decisions(limit: int = Query(default=50, ge=1, le=500)):
    items = routing.decisions(limit)
    every = routing.decisions(routing.LOG_KEEP)
    return {"decisions": items, "summary": {
        "total": len(every),
        "local": sum(1 for d in every if d.get("local")),
        "cloud": sum(1 for d in every if not d.get("local")),
        "private_kept_local": sum(1 for d in every if d.get("sensitive")),
        "by_category": dict(Counter(d.get("category") for d in every)),
        "by_engine": dict(Counter(d.get("chosen_name") or d.get("chosen") for d in every)),
    }}
