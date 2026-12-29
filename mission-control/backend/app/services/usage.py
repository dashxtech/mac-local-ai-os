"""162I: token usage and cost accounting from stored Ask AI messages."""
import json
from datetime import datetime, timedelta, timezone

from fastapi import APIRouter, Depends, Query

from app.services.conversation_store import database
from app.services.model_operations import authorize

router = APIRouter(
    prefix="/api/v1/ai/usage",
    tags=["usage"],
    dependencies=[Depends(authorize)],
)


def empty():
    return {
        "responses": 0,
        "prompt_tokens": 0,
        "completion_tokens": 0,
        "cost_usd": 0.0,
        "generation_seconds": 0.0,
    }


def add(bucket, stats):
    bucket["responses"] += 1
    bucket["prompt_tokens"] += int(stats.get("prompt_tokens") or 0)
    bucket["completion_tokens"] += int(stats.get("tokens") or 0)
    bucket["cost_usd"] += float(stats.get("cost_usd") or 0)
    bucket["generation_seconds"] += float(stats.get("duration") or 0)


def finish(bucket):
    bucket["cost_usd"] = round(bucket["cost_usd"], 6)
    secs = bucket["generation_seconds"]
    bucket["generation_seconds"] = round(secs, 2)
    bucket["avg_tokens_per_second"] = (
        round(bucket["completion_tokens"] / secs, 1) if secs > 0 else None
    )
    return bucket


@router.get("")
async def usage(days: int = Query(default=30, ge=1, le=3650)):
    since = (
        datetime.now(timezone.utc) - timedelta(days=days)
    ).isoformat(timespec="milliseconds").replace("+00:00", "Z")

    async with database() as db:
        async with db.execute(
            """
            SELECT provider, model, stats_json, created_at
            FROM messages
            WHERE role = 'assistant'
              AND status IN ('complete', 'cancelled')
              AND created_at >= ?
            """,
            (since,),
        ) as cursor:
            rows = await cursor.fetchall()

    total = empty()
    by_provider = {}
    by_model = {}
    by_day = {}

    for row in rows:
        try:
            stats = json.loads(row["stats_json"] or "{}")
        except ValueError:
            stats = {}

        provider = row["provider"] or "splash"
        model = row["model"] or "unknown"
        day = (row["created_at"] or "")[:10]

        add(total, stats)
        add(by_provider.setdefault(provider, empty()), stats)
        add(by_model.setdefault(f"{provider}:{model}", empty()), stats)
        add(by_day.setdefault(day, empty()), stats)

    return {
        "days": days,
        "since": since,
        "local_providers": ["splash"],
        "total": finish(total),
        "by_provider": {k: finish(v) for k, v in sorted(by_provider.items())},
        "by_model": {k: finish(v) for k, v in sorted(by_model.items())},
        "by_day": {k: finish(v) for k, v in sorted(by_day.items())},
    }
