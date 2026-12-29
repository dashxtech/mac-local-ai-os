"""SSE keepalive: comments only between events, errors and the end pass through."""
import asyncio

import pytest

from app.services.ai_gateway import with_keepalive


async def collect(gen):
    return [x async for x in gen]


def test_keepalive_between_events_only():
    async def slow():
        yield "data: 1\n"
        await asyncio.sleep(0.05)          # inside an event: no keepalive here
        yield "\n"
        await asyncio.sleep(0.05)          # between events: keepalive
        yield "data: 2\n\n"
    out = asyncio.run(collect(with_keepalive(slow(), every=0.02)))
    assert out[0] == "data: 1\n" and out[1] == "\n"
    assert ": keepalive\n\n" in out[2:-1] and out[-1] == "data: 2\n\n"


def test_errors_pass_through_and_source_is_closed():
    closed = []

    async def bad():
        try:
            yield "data: x\n\n"
            raise ValueError("boom")
        finally:
            closed.append(True)
    with pytest.raises(ValueError):
        asyncio.run(collect(with_keepalive(bad(), every=1)))
    assert closed == [True]

    async def endless():
        try:
            while True:
                yield "data: y\n\n"
                await asyncio.sleep(0.01)
        finally:
            closed.append("endless")

    async def first_only():
        g = with_keepalive(endless(), every=1)
        item = await g.__anext__()
        await g.aclose()
        return item
    assert asyncio.run(first_only()) == "data: y\n\n" and "endless" in closed
