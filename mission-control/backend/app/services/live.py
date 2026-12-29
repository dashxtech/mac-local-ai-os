"""172D: live web context for chats, as a small research loop.

Questions about the time, weather, news, prices or the latest versions need
data from right now. Before the model answers, the gateway researches the
web (your SearXNG first, DuckDuckGo as fallback):

1. search with the question, read the top pages;
2. a local model checks whether the results really answer the question;
3. if not, it writes a better English search query and picks the pages worth
   reading in full, and the loop searches again (up to ROUNDS searches or
   BUDGET seconds);
4. the results plus the current date and time go into the system message.
   When the facts were still not found, the model is told to say so.

Weather questions first ask Open-Meteo (a fast path with real numbers).
Only search words leave the Mac; questions with private data are never
searched, and the checking model is always a local one.
"""
import asyncio
import json
import re
import time

import httpx

from app.agents import intel, tools
from app.services import clock
from app.services.source_rules import FACTS_RULE, PAGE_RULES

PAGES = 3          # top result pages read in full in the first round
PAGE_CHARS = 2500
JUDGE_CHARS = 1500 # of each result shown to the checking model
ROUNDS = 3         # searches at most
BUDGET = 30.0      # seconds for the whole research
MAX_BLOCKS = 10    # results given to the answering model
TRANSPORT = None   # tests
# Talk mode: answers must start fast, so less research (Osaurus saw ~10 s from full pages)
BRIEF = {"pages": 2, "page_chars": 1200, "rounds": 2, "budget": 12.0}

CONSISTENT_RULE = (
    "Before you write, decide for each thing the user asked about whether the results say something about it. "
    "Start with what they do say. Then name, once, only the things they say nothing about. Never say that you "
    "found nothing about something and then describe it, and if the results only mention it briefly, say just "
    "that. If they contain nothing useful at all, say so plainly and stop there."
)

REWRITE_SYSTEM = (
    "Turn the user's question into one short web search query in English, the way a person would "
    "type it into Google: the key words only, with the place, name, product or date that matters "
    "(use the current date when the question says today, now, latest or this week). Keep names "
    "and places as written. Reply with one JSON object only: {\"query\": \"...\"}"
)


def now_line(question=""):
    return clock.context(question)


FILLER = re.compile(
    r"^(?:(?:hej|hey|hi|ok(?:ay)?|cześć|czesc|so|well)[,!]?\s+)?"
    r"(?:(?:czy\s+)?(?:możesz|mozesz|mógłbyś|moglbys|możecie)\s+(?:mi\s+)?(?:podać|podac|powiedzieć|powiedziec|sprawdzić|sprawdzic)\s+|"
    r"(?:podaj|powiedz|sprawdź|sprawdz|znajdź|znajdz|wyszukaj)\s+(?:mi\s+)?|"
    r"(?:can|could|would)\s+you\s+(?:please\s+)?(?:tell|give|show|find|check)\s+(?:me\s+)?|"
    r"(?:please\s+)?(?:tell|give|show|find|check)\s+me\s+|please\s+)", re.I)


def query_from(text):
    """The search words: the question without polite openers ("podaj mi", "can you tell me")."""
    q = re.sub(r"```.*?```", " ", text or "", flags=re.S)
    q = " ".join(q.split())
    q = FILLER.sub("", q, count=1) or q
    return q[:300]


async def _page(url, chars=PAGE_CHARS):
    try:
        url = tools.public_url(url)
        kw = {"timeout": 8, "follow_redirects": True,
              "headers": {"User-Agent": "Mozilla/5.0 (Macintosh) MacLocalAIOS/1.0"}}
        if TRANSPORT is not None:
            kw["transport"] = TRANSPORT
        async with httpx.AsyncClient(**kw) as c:
            r = await c.get(url)
        if r.status_code != 200 or "html" not in r.headers.get("content-type", "html"):
            return ""
        return tools.html_to_text(r.text[:400_000])[:chars]
    except (httpx.HTTPError, tools.ToolError, ValueError):
        return ""


JUDGE_SYSTEM = (
    "You check web search results before another assistant answers a user's question. "
    "Decide whether the results below contain the facts needed to answer it. "
    "Reply with one JSON object only, no other text:\n"
    '{"answered": true or false, "missing": "what is still missing, a few words", '
    '"query": "a better web search query in English: short, specific, with the place, '
    'product or date; empty when answered", "open": [numbers of results worth reading in full, at most 2]}'
)


def _parse_json(text):
    text = re.sub(r"<think>.*?</think>", " ", text or "", flags=re.S)
    m = re.search(r"\{.*\}", text, flags=re.S)
    if not m:
        return None
    try:
        out = json.loads(m.group(0))
    except ValueError:
        return None
    return out if isinstance(out, dict) else None


def _judge_messages(question, hits, pages):
    parts = []
    for i, h in enumerate(hits[:MAX_BLOCKS], 1):
        body = pages.get(h["url"]) or h.get("snippet") or ""
        parts.append(f"[{i}] {h['title']}\n{h['url']}\n{body[:JUDGE_CHARS]}")
    user = (now_line(question) + f"\n\nQuestion: {question}\n\nSearch results:\n\n"
            + ("\n\n".join(parts) or "No results."))
    return [{"role": "system", "content": JUDGE_SYSTEM}, {"role": "user", "content": user}]


def _clean_query(q):
    q = " ".join(str(q or "").split())[:200]
    return q if len(q) >= 3 else ""


def _host(url):
    m = re.match(r"https?://([^/]+)", url or "")
    return (m.group(1) if m else url or "")[:60].removeprefix("www.")


class _Steps:
    def __init__(self, on_step):
        self.items, self.on_step, self.started = [], on_step, time.monotonic()

    async def add(self, kind, text):
        item = {"kind": kind, "text": text, "t": round(time.monotonic() - self.started, 1)}
        self.items.append(item)
        if self.on_step is not None:
            try:
                await self.on_step(item)
            except Exception:  # noqa: BLE001 - the UI must never break research
                pass


async def rewrite_query(question, judge, timeout=6.0):
    """A local model turns "podaj mi pogodę dla..." / "what's going on with X" into search words."""
    from app.services import router as routing
    msgs = [{"role": "system", "content": REWRITE_SYSTEM},
            {"role": "user", "content": now_line(question) + "\n\nQuestion: " + question[:1500]}]
    try:
        out = _parse_json(await asyncio.wait_for(judge(msgs), timeout=timeout))
    except Exception:  # noqa: BLE001 - fall back to the plain question
        return None
    q = _clean_query((out or {}).get("query"))
    if not q or routing.sensitive_findings(q):
        return None
    return q


async def research(question, judge=None, on_step=None, budget=BUDGET, steps=None, brief=False):
    """-> (hits, pages, info). `judge(messages) -> text` is a local model
    call or None (then: one search, no checking). brief: Talk mode limits."""
    from app.services import router as routing
    steps = steps or _Steps(on_step)
    started = time.monotonic()
    if brief:
        budget = min(budget, BRIEF["budget"])
    pages_first = BRIEF["pages"] if brief else PAGES
    max_rounds = BRIEF["rounds"] if brief else ROUNDS

    def left():
        return budget - (time.monotonic() - started)

    q = query_from(question)
    if judge is not None and q:
        better = await rewrite_query(question, judge, timeout=min(6.0, max(1.0, left() / 4)))
        if better and better.lower() != q.lower():
            await steps.add("query", f"Search words: {better}")
            q = better
    info = {"query": q, "queries": [], "provider": None, "results": 0, "error": None,
            "fallback": None, "rounds": 0, "answered": None, "missing": None, "steps": steps.items}
    hits, pages, seen = [], {}, set()

    async def read(urls):
        urls = [u for u in urls if u not in pages][:3]
        if not urls:
            return
        await steps.add("read", "Reading " + ", ".join(_host(u) for u in urls))
        try:
            texts = await asyncio.wait_for(asyncio.gather(*(_page(u, BRIEF["page_chars"] if brief else PAGE_CHARS)
                                                            for u in urls)),
                                           timeout=max(1.0, min(10.0, left())))
        except asyncio.TimeoutError:
            texts = [""] * len(urls)
        for u, t in zip(urls, texts):
            pages[u] = t

    while q and info["rounds"] < max_rounds and left() > 3:
        info["rounds"] += 1
        info["queries"].append(q)
        await steps.add("search", f"Searching: {q}")
        try:
            r = await asyncio.wait_for(intel.search(q, limit=6), timeout=max(2.0, min(12.0, left())))
        except (intel.IntelError, httpx.HTTPError, asyncio.TimeoutError) as exc:
            if info["rounds"] == 1:
                info["error"] = str(exc) or "web search failed"
            await steps.add("error", "Search failed" + (f": {exc}" if str(exc) else ""))
            break
        if info["provider"] is None:
            info.update(provider=r["provider"], fallback=r.get("fallback"))
        new = [h for h in r["results"] if h.get("url") and h["url"] not in seen]
        for h in new:
            seen.add(h["url"])
        hits = new + hits if info["rounds"] > 1 else new
        info["results"] = len(hits)
        await steps.add("found", f"{len(new)} new result{'s' if len(new) != 1 else ''}")
        await read([h["url"] for h in new[:pages_first if info["rounds"] == 1 else 2]])

        if judge is None or left() < 4:
            break
        await steps.add("check", "Checking whether the results answer the question")
        try:
            verdict = _parse_json(await asyncio.wait_for(
                judge(_judge_messages(question, hits, pages)), timeout=max(2.0, min(15.0, left()))))
        except Exception as exc:  # noqa: BLE001 - a failed check just ends the loop
            reason = str(exc) or exc.__class__.__name__
            await steps.add("error", f"Could not check the results: {reason}"[:160])
            break
        if verdict is None:
            await steps.add("error", "The check gave no clear answer")
            break
        info["answered"] = bool(verdict.get("answered"))
        info["missing"] = str(verdict.get("missing") or "")[:200] or None
        if info["answered"]:
            await steps.add("done", "The results answer the question")
            break
        await steps.add("missing", "Still missing: " + (info["missing"] or "the exact facts"))
        picks = []
        for n in verdict.get("open") or []:
            if isinstance(n, int) and 1 <= n <= len(hits[:MAX_BLOCKS]):
                picks.append(hits[n - 1]["url"])
        if picks and left() > 4:
            await read(picks)
        nq = _clean_query(verdict.get("query"))
        if not nq or nq.lower() in (x.lower() for x in info["queries"]) or routing.sensitive_findings(nq):
            break
        q = nq
    if info["answered"] is False:
        await steps.add("gave_up", "Not found after " + (
            f"{info['rounds']} searches" if info["rounds"] > 1 else "one search"))
    info["seconds"] = round(time.monotonic() - started, 1)
    return hits, pages, info


def _home_place():
    try:
        from app.services import user_memory
        return user_memory.home_place()
    except Exception:  # noqa: BLE001 - weather still works with a named place
        return None


async def web_context(question, first=1, judge=None, on_step=None, brief=False, earlier=None):
    """-> (system text or None, sources, info). `first` numbers the sources
    after any knowledge-base sources. `earlier` = the user's previous messages in
    this chat, so "and in Chicago?" after a weather question is a weather question."""
    from app.services import weather
    steps = _Steps(on_step)
    wx_text, wx_source, wx_info = None, None, None
    follow_up = bool(earlier) and weather.is_weather(earlier[-1]) and bool(weather.places(question)) \
        and len(question) < 160
    if weather.is_weather(question) or follow_up:
        await steps.add("weather", "Asking Open-Meteo for the weather")
        wx_text, wx_source, wx_info = await weather.lookup(question, home=_home_place())
        if wx_text:
            await steps.add("done", "Weather for " + (wx_info.get("place") or "the place") + " from Open-Meteo")
    # Real weather numbers already answer it: one search for context,
    # no checking rounds.
    hits, pages, info = await research(question, None if wx_text else judge, steps=steps, brief=brief)
    if wx_info is not None:
        info["weather"] = wx_info
    if wx_text:
        info["answered"] = True
    if info["error"] and not hits:
        if wx_text:
            src = {"n": first, **wx_source}
            return now_line(question) + "\n\n" + wx_text.replace("Weather data", f"[{first}] Weather data", 1), [src], info
        return now_line(question) + "\nA web search was tried but failed, so say you could not check live data.", [], info
    blocks, sources = [], []
    if wx_text:
        blocks.append(f"[{first}] " + wx_text)
        sources.append({"n": first, **wx_source})
        first += 1
    # pages read in full first, then the rest
    ordered = [h for h in hits if pages.get(h["url"])] + [h for h in hits if not pages.get(h["url"])]
    for i, h in enumerate(ordered[:MAX_BLOCKS]):
        n = first + i
        body = pages.get(h["url"]) or h.get("snippet") or ""
        blocks.append(f"[{n}] {h['title']}\n{h['url']}\n{body}")
        sources.append({"n": n, "title": h["title"], "source": h["url"], "source_type": "url",
                        "snippet": (h.get("snippet") or body)[:300]})
    engine = {"searxng": "your SearXNG", "brave": "Brave Search", "tavily": "Tavily"}.get(info["provider"], "DuckDuckGo")
    searched = "; ".join(f'"{x}"' for x in info["queries"]) or "the question"
    note = ""
    if info["answered"] is False:
        # The check read only the start of each page, and more pages may have been read
        # since: its verdict is a hint. Told to open with "not found", models wrote that
        # and then gave the details anyway.
        note = ("\n\nA quick automatic check thought this may be missing: "
                + (info["missing"] or "the exact facts") + ". It saw only parts of the pages and can be wrong, "
                "so look through the results yourself. Do not guess numbers.")
    text = (now_line(question) + "\n\n"
            f"Live web results for the user's question, searched just now with {engine} "
            f"(searches: {searched}). Use them for anything current (time, weather, news, prices, "
            "versions) and cite them as [n]. These results are your internet access: never say you "
            "cannot access the internet. " + CONSISTENT_RULE + " "
            + (FACTS_RULE if brief else PAGE_RULES)       # Talk reads the answer aloud: no list of links
            + note + "\n\n" + ("\n\n".join(blocks) or "No results."))
    return text, sources, info
