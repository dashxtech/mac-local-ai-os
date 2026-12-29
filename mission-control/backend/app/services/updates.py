"""Newer versions of everything else this app downloads: one list, one button.

engine_updates and uv_tools look after the local engines and uv programs. This
file does the same for the rest, each kind in its own module:

    cli:      Claude Code, Codex, Antigravity          (cli_updates)
    model:    models from Hugging Face                 (model_updates)
    ollama:   models of a connected Ollama             (model_updates)
    mcp:      MCP servers and App Catalog programs     (mcp_updates)
    addon:    voice engine, Linux sandbox              (addon_updates)
    node:     the agent on other machines              (node_updates)

A source has `items()` (what is installed, without asking the internet),
`latest(item)` (asks the maker which version is newest) and `update(item, job)`;
some have `previous(item, job)` too. An item is
    {key, name, installed, where}                      always
    {kind, blocked, previous, quiet, hint, ...}        when it applies
`blocked` says why it cannot be updated from here, `quiet` keeps it out of the
notifications, `by_hand` announces it although it is blocked. Results of the checks live in data/engine-updates.json.
"""
import asyncio
import inspect
import logging
import time

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel, ConfigDict, Field

from app.services import engine_install as ei, engine_updates as eu
from app.services.engine_install import InstallError

log = logging.getLogger("updates")
AT_ONCE = 4             # checks running side by side


def sources():
    from app.services import addon_updates, cli_updates, mcp_updates, model_updates, node_updates
    return {"cli": cli_updates.CLIS, "model": model_updates.MODELS, "ollama": model_updates.OLLAMA,
            "mcp": mcp_updates.SERVERS, "addon": addon_updates.ADDONS, "node": node_updates.NODES}


class Source:
    """Base of the kinds above."""

    def items(self):
        return []

    async def latest(self, item):
        """-> {"latest": text, ...}; every value is remembered and shown."""
        raise NotImplementedError

    def available(self, item, state):
        return eu.newer(state.get("latest"), item["installed"])

    async def update(self, item, job):
        raise NotImplementedError

    previous = None


async def _items(source):
    if inspect.iscoroutinefunction(source.items):
        return await source.items()
    return await asyncio.to_thread(source.items)


def view(source, item):
    s = eu.saved(item["key"])
    fresh = s.get("latest") is not None
    return {"kind": None, "blocked": None, "previous": None, "quiet": False, "hint": None, **item,
            "latest": s.get("latest"), "published": s.get("published"), "size": s.get("size"),
            "available": fresh and source.available(item, s),
            "checked_at": s.get("checked_at") if fresh else None, "error": s.get("error"),
            "job": ei.public_job(ei.JOBS.get(item["key"]))}


async def listing(groups=None):
    out = []
    for name, source in sources().items():
        if groups and name not in groups:
            continue
        try:
            out += [{**view(source, i), "group": name} for i in await _items(source)]
        except Exception:  # noqa: BLE001 - one broken kind must not hide the others
            log.exception("updates: %s", name)
    return out


async def check(source, item):
    """Asks for the newest version now. Never raises."""
    try:
        found = await source.latest(item)
        eu.save(item["key"], **found, checked_at=time.time(), tried_at=time.time(), error=None)
    except InstallError as exc:
        eu.save(item["key"], tried_at=time.time(), error=str(exc)[:200])
    except Exception as exc:  # noqa: BLE001
        log.warning("updates: %s: %r", item["key"], exc)
        eu.save(item["key"], tried_at=time.time(), error="The answer had no version number we can read")
    return view(source, item)


async def check_all(groups=None, only_due=False):
    gate = asyncio.Semaphore(AT_ONCE)

    async def one(source, item):
        async with gate:
            v = await check(source, item)
        if only_due and not v["quiet"] and (not v["blocked"] or v.get("by_hand")):
            await eu.announce(item["key"], item["name"], v, item["where"])
    work = []
    for name, source in sources().items():
        if groups and name not in groups:
            continue
        try:
            found = await _items(source)
        except Exception:  # noqa: BLE001
            log.exception("updates: %s", name)
            continue
        work += [one(source, i) for i in found if not only_due or eu.due(i["key"])]
    await asyncio.gather(*work)


async def idle(name, job, busy=None):
    """Waits until no answer is being written (and `busy()` gives no reason to wait)."""
    from app.services import ai_gateway
    end = time.monotonic() + eu.WAIT_IDLE
    while True:
        why = "an answer is being written" if ai_gateway.open_answers > 0 or ai_gateway.chat_active else None
        if why is None and busy is not None:
            why = await busy()
        if why is None:
            return
        if time.monotonic() > end:
            raise InstallError(f"{name} was in use the whole time ({why}), so it was not changed. Try again later.")
        job["step"] = f"Waiting for {name}: {why}"
        await asyncio.sleep(eu.POLL)


async def _run(source, item, job):
    job["step"] = "Looking up the newest version"
    v = await check(source, item)
    if v["error"]:
        raise InstallError("Could not look up the newest version: " + v["error"])
    if not v["available"]:
        job["note"] = "You already have the newest version."
        return
    job["version"] = v["latest"]
    await source.update({**item, **v}, job)


# ---- API ------------------------------------------------------------------------------------

router = APIRouter(prefix="/api/v1/updates", tags=["updates"], dependencies=[Depends(ei._authorize)])


def _groups(names):
    unknown = [n for n in names or [] if n not in sources()]
    if unknown:
        raise HTTPException(404, "Unknown kind: " + ", ".join(unknown))
    return names or None


@router.get("")
async def get_updates(group: list[str] = Query(default=[], max_length=10)):
    return {"items": await listing(_groups(group))}


class CheckBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    groups: list[str] = Field(default_factory=list, max_length=10)


@router.post("/check")
async def post_check(body: CheckBody, request: Request):
    ei._admin(request)
    groups = _groups(body.groups)
    await check_all(groups)
    return {"items": await listing(groups)}


class KeyBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    key: str = Field(min_length=3, max_length=300)


async def _find(key, request):
    ei._admin(request)
    source = sources().get(key.split(":", 1)[0])
    item = next((i for i in await _items(source) if i["key"] == key), None) if source else None
    if item is None:
        raise HTTPException(404, "This is no longer installed")
    return source, item


@router.post("/update", status_code=202)
async def post_update(body: KeyBody, request: Request):
    source, item = await _find(body.key, request)
    if item.get("blocked"):
        raise HTTPException(409, item["blocked"])
    return ei.public_job(ei.start(item["key"], "update", lambda job: _run(source, item, job)))


@router.post("/previous", status_code=202)
async def post_previous(body: KeyBody, request: Request):
    source, item = await _find(body.key, request)
    if source.previous is None or not item.get("previous"):
        raise HTTPException(409, "There is no previous version to go back to")
    return ei.public_job(ei.start(item["key"], "previous", lambda job: source.previous(item, job)))
