"""Live answers research: search, a local model checks, refine, search again."""
import asyncio
import json

from app.agents import intel
from app.services import live


def _setup(monkeypatch, results):
    queries = []

    async def fake_search(q, limit=8, settings=None):
        queries.append(q)
        return {"provider": "searxng", "fallback": None, "results": results(q)}
    monkeypatch.setattr(intel, "search", fake_search)
    read = []

    async def page(url, chars=None):
        read.append(url)
        return "Full page: " + url
    monkeypatch.setattr(live, "_page", page)
    return queries, read


def test_refines_in_english_until_answered(monkeypatch):
    queries, read = _setup(monkeypatch, lambda q: [
        {"title": f"R {q}", "url": f"https://ex.com/{len(q)}", "snippet": "s"},
        {"title": f"R2 {q}", "url": f"https://ex.com/b{len(q)}", "snippet": "s"}])
    verdicts = iter([
        {"answered": False, "missing": "the release date", "query": "Splash 2.0 release date", "open": [2]},
        {"answered": True},
    ])
    seen = []

    async def judge(msgs):
        if msgs[0]["content"] == live.REWRITE_SYSTEM:
            return "{}"  # no better search words: the question is searched as typed
        seen.append(msgs[1]["content"])
        return "ok here: " + json.dumps(next(verdicts))
    steps = []

    async def on_step(item):
        steps.append(item["kind"])
    text, sources, info = asyncio.run(live.web_context("kiedy wyszedł splash 2.0?", judge=judge, on_step=on_step))
    assert queries == ["kiedy wyszedł splash 2.0?", "Splash 2.0 release date"]
    assert info["rounds"] == 2 and info["answered"] is True
    assert steps[:2] == ["search", "found"] and "check" in steps and "missing" in steps and steps[-1] == "done"
    assert "Question: kiedy wyszedł splash 2.0?" in seen[0]
    assert '"Splash 2.0 release date"' in text and "may be missing" not in text
    assert len(sources) == 4 and all(s["n"] == i + 1 for i, s in enumerate(sources))


def test_gives_up_and_says_so(monkeypatch):
    queries, _ = _setup(monkeypatch, lambda q: [{"title": "x", "url": f"https://ex.com/{q}", "snippet": "s"}])
    n = iter(range(10))

    async def judge(msgs):
        return json.dumps({"answered": False, "missing": "the score", "query": f"match score {next(n)}"})
    text, _, info = asyncio.run(live.web_context("wynik meczu wczoraj", judge=judge))
    assert len(queries) == live.ROUNDS and info["answered"] is False
    assert "may be missing: the score" in text and info["steps"][-1]["kind"] == "gave_up"
    # the check is a hint: the answer must not open with "not found" and then give the details
    assert "at the start" not in text and live.CONSISTENT_RULE in text


def test_no_judge_or_broken_judge_is_one_search(monkeypatch):
    queries, _ = _setup(monkeypatch, lambda q: [{"title": "x", "url": "https://ex.com/1", "snippet": "s"}])
    asyncio.run(live.web_context("latest python version"))
    assert len(queries) == 1

    async def judge(msgs):
        raise RuntimeError("engine down")
    _, _, info = asyncio.run(live.web_context("latest python version", judge=judge))
    assert len(queries) == 2 and info["answered"] is None
    assert any("engine down" in s["text"] for s in info["steps"])


def test_sensitive_refined_query_is_not_searched(monkeypatch):
    queries, _ = _setup(monkeypatch, lambda q: [{"title": "x", "url": "https://ex.com/1", "snippet": "s"}])

    async def judge(msgs):
        return json.dumps({"answered": False, "query": "password: hunter2hunter2 token: abcdefghijkl123"})
    asyncio.run(live.web_context("latest python version", judge=judge))
    assert len(queries) == 1


def test_engine_picked_by_hand_still_gets_live_data(monkeypatch):
    from app.services import router as routing
    assert routing.classify("jaka jest pogoda w Cedar Rapids jutro?")[0] in routing.WEB_CATEGORIES
    assert routing.classify("jak masz na imie")[0] not in routing.WEB_CATEGORIES
