"""HTTP API for phase 9 (170): usage & costs, budgets, subscriptions, marketplace."""
import asyncio

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, ConfigDict, Field

from app.services import audit_log
from app.services.model_operations import authorize
from app.usage import budgets, currency, ledger, marketplace, subscriptions

auth = [Depends(authorize)]
costs_router = APIRouter(prefix="/api/v1/costs", tags=["usage"], dependencies=auth)


@costs_router.get("")
async def costs(days: int = Query(default=30, ge=1, le=3650)):
    return await asyncio.to_thread(ledger.summary, days)


@costs_router.get("/performance")
async def performance(days: int = Query(default=30, ge=1, le=3650)):
    return {"models": await asyncio.to_thread(ledger.performance, days)}


class Price(BaseModel):
    model_config = ConfigDict(extra="forbid")
    pattern: str = Field(min_length=1, max_length=120)
    provider: str = Field(default="*", max_length=80)
    input: float = Field(ge=0, le=10000)
    output: float = Field(ge=0, le=10000)


@costs_router.get("/pricing")
async def get_pricing():
    return {"models": ledger.pricing(), "subscription_providers": sorted(ledger.SUBSCRIPTION_PROVIDERS)}


@costs_router.put("/pricing")
async def put_pricing(body: list[Price]):
    models = ledger.save_pricing([p.model_dump() for p in body])
    audit_log.record("costs.pricing", {"models": len(models)})
    return {"models": models}


class Budget(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: str | None = Field(default=None, max_length=40)
    name: str = Field(min_length=1, max_length=60)
    scope: str = Field(pattern="^(global|agent|project|provider)$")
    target: str | None = Field(default=None, max_length=80)
    period: str = Field(default="month", pattern="^(day|week|month)$")
    limit_cost: float | None = Field(default=None, ge=0, le=1_000_000)
    limit_tokens: int | None = Field(default=None, ge=0, le=10_000_000_000)
    action: str = Field(default="warn", pattern="^(warn|block)$")
    enabled: bool = True
    currency: str = Field(default="USD", pattern="^[A-Za-z]{3}$")


@costs_router.get("/budgets")
async def get_budgets():
    return {"budgets": await asyncio.to_thread(budgets.all_status)}


@costs_router.put("/budgets")
async def put_budgets(body: list[Budget]):
    try:
        budgets.save([b.model_dump() for b in body])
    except ValueError as exc:
        raise HTTPException(422, str(exc))
    audit_log.record("costs.budgets", {"budgets": len(body)})
    return {"budgets": await asyncio.to_thread(budgets.all_status)}


class CurrencyBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    display: str | None = Field(default=None, pattern="^[A-Za-z]{3}$")
    rates: dict[str, float | None] | None = None


@costs_router.get("/currency")
async def get_currency():
    return currency.settings()


@costs_router.put("/currency")
async def put_currency(body: CurrencyBody):
    try:
        s = currency.save(display=body.display, rates=body.rates)
    except (currency.CurrencyError, ValueError) as exc:
        raise HTTPException(422, str(exc))
    audit_log.record("costs.currency", {"display": s["display"]})
    return s


@costs_router.post("/currency/refresh")
async def refresh_currency():
    try:
        s = await currency.refresh_from_ecb()
    except currency.CurrencyError as exc:
        raise HTTPException(502, str(exc))
    audit_log.record("costs.currency", {"display": s["display"], "source": "ECB"})
    return s


# ---- subscriptions -----------------------------------------------------------------------

subs_router = APIRouter(prefix="/api/v1/subscriptions", tags=["subscriptions"], dependencies=auth)


class Subscription(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: str | None = Field(default=None, max_length=40)
    name: str = Field(min_length=1, max_length=80)
    provider: str = Field(default="", max_length=40)
    plan: str = Field(default="", max_length=60)
    price: float | None = Field(default=None, ge=0, le=100000)
    currency: str = Field(default="USD", max_length=8)
    cycle: str = Field(default="month", pattern="^(month|year)$")
    renews_on: str | None = Field(default=None, max_length=10)
    auth: str = Field(default="", max_length=120)
    limits: str = Field(default="", max_length=300)
    url: str = Field(default="", max_length=300)
    remind_days: int = Field(default=7, ge=0, le=60)


@subs_router.get("")
async def get_subscriptions():
    return await asyncio.to_thread(subscriptions.overview)


@subs_router.put("")
async def put_subscriptions(body: list[Subscription]):
    try:
        subscriptions.save([s.model_dump() for s in body])
    except ValueError:
        raise HTTPException(422, "Renewal date must be YYYY-MM-DD")
    audit_log.record("subscriptions.update", {"count": len(body)})
    return await asyncio.to_thread(subscriptions.overview)


# ---- marketplace -----------------------------------------------------------------------------

market_router = APIRouter(prefix="/api/v1/marketplace", tags=["marketplace"], dependencies=auth)


@market_router.get("")
async def catalog():
    return {"packages": await asyncio.to_thread(marketplace.catalog),
            "keys": list(marketplace.trusted_keys().values())}


class Install(BaseModel):
    model_config = ConfigDict(extra="forbid")
    # None = one-click Add: a skill goes into the agents it is made for
    skill_agents: list[str] | None = Field(default=None, max_length=50)
    allow_unsigned: bool = False


@market_router.post("/{pkg_id}/install")
async def install(pkg_id: str, body: Install):
    try:
        rec = await asyncio.to_thread(marketplace.install, pkg_id, body.skill_agents, body.allow_unsigned)
    except KeyError:
        raise HTTPException(404, "No such package")
    except (marketplace.PackageError, ValueError) as exc:
        raise HTTPException(422, str(exc))
    audit_log.record("package.install", {"package": pkg_id, "version": rec["version"], "trust": rec["trust"]})
    return rec


@market_router.post("/{pkg_id}/uninstall")
async def uninstall(pkg_id: str):
    try:
        rec = await asyncio.to_thread(marketplace.uninstall, pkg_id)
    except KeyError:
        raise HTTPException(404, "Package is not installed")
    audit_log.record("package.uninstall", {"package": pkg_id})
    return rec


@market_router.post("/import", status_code=201)
async def import_package(doc: dict):
    try:
        pkg, rep = await asyncio.to_thread(marketplace.import_package, doc)
    except marketplace.PackageError as exc:
        raise HTTPException(422, str(exc))
    audit_log.record("package.import", {"package": pkg["id"], "version": pkg["version"], "trust": rep["trust"]})
    return {"id": pkg["id"], "version": pkg["version"], **rep}


class Key(BaseModel):
    model_config = ConfigDict(extra="forbid")
    key_id: str = Field(min_length=2, max_length=40)
    public: str = Field(min_length=40, max_length=60)
    name: str = Field(default="", max_length=60)


@market_router.post("/keys", status_code=201)
async def add_key(body: Key):
    try:
        marketplace.add_key(body.key_id, body.public, body.name)
    except marketplace.PackageError as exc:
        raise HTTPException(422, str(exc))
    audit_log.record("package.key_add", {"key": body.key_id})
    return {"ok": True}


@market_router.delete("/keys/{key_id}", status_code=204)
async def remove_key(key_id: str):
    marketplace.remove_key(key_id)
    audit_log.record("package.key_remove", {"key": key_id})


ROUTERS = [costs_router, subs_router, market_router]
