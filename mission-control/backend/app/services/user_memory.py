"""Memory about you: what the app knows about the person using it, in layers.

* About me  - a short text you write yourself (who you are, how you like answers).
* Facts     - short sentences: things you told it ("remember that ..." / "zapamiętaj,
              że ...") and things a LOCAL model noticed in your messages. Pinned facts
              are always used; the others fade (salience halves every 30 days unless a
              fact keeps being useful) and are only used when they fit the question.
* Episodes  - one or two sentences per earlier conversation, so "like last time"
              works. Also written by a local model.

Before each chat answer a small block (about 800 tokens at most) with only the
relevant parts goes into the system message. It never leaves the Mac unless
"Use with cloud engines" is on, and then secret masking still applies.
Everything is stored in data/user-memory.json (0600) and can be edited or
deleted on the Memory page. Learning uses local models only.

Ideas from Osaurus (MIT, docs/MEMORY.md), written fresh for this app.
"""
import asyncio
import json
import logging
import math
import os
import re
import threading
import time
import unicodedata
import uuid
from datetime import datetime, timezone

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field

from app.core.config import DATA_DIR
from app.services import audit_log

log = logging.getLogger(__name__)
FILE = DATA_DIR / "user-memory.json"
BUDGET_CHARS = 3200            # about 800 tokens
HALF_LIFE_DAYS = 30
MAX_FACTS = 400
MAX_EPISODES = 300
MAX_FACT = 300
LEARN_DELAY = 15               # seconds after an answer, so learning never slows the answer
QUIET_SECONDS = 20             # ...and only once no chat used the local engine for this long
MAX_WAIT = 30 * 60             # give up waiting for a quiet moment after this
JUDGE_TIMEOUT = 45
POLL_SECONDS = 3
JUDGE = None                   # tests: async fn(messages) -> text ; else a local model
_lock = threading.RLock()
_pending = set()
_waiting = {}                  # conversation id -> {"texts": [...], "task": task}

STOP = set("""a an the and or but if of to in on at for with from by is are was were be been am i me my mine you your
it its this that these those what which who how when where why do does did can could would should will not no yes
please just also so than then there here about as into over under very more most some any all
i w z na do że to jest są był była było jak co czy nie tak się mi mnie mój moja moje mojego ty twój
ten ta te tego tej o od po przy dla jako ale lub albo czyli już jeszcze bardzo może można proszę""".split())

REMEMBER_RE = re.compile(r"^\s*(?:please\s+)?(?:remember|note)(?:\s+that)?[:,]?\s+(.{3,})$|"
                         r"^\s*(?:proszę\s+)?zapami[eę]taj(?:\s+sobie)?(?:,?\s*że)?[:,]?\s+(.{3,})$", re.I | re.S)
FORGET_RE = re.compile(r"^\s*(?:please\s+)?forget(?:\s+that)?[:,]?\s+(.{3,})$|"
                       r"^\s*(?:proszę\s+)?zapomnij(?:,?\s*że)?[:,]?\s+(.{3,})$", re.I | re.S)
# "call me Michał" / "mam na imię Michał": the name is saved right away (no model needed)
NAME_RE = re.compile(r"\b(?:call me|my name is|my name's|i'm called|mów mi|mow mi|nazywam się|nazywam sie|"
                     r"mam na imi[eę]|na imi[eę] mam|moje imi[eę](?:\s+to)?|imi[eę] mam|my first name is)\s+([^\W\d_][\w'-]{1,30}(?:\s+[^\W\d_][\w'-]{1,30})?)", re.I)
NOT_NAMES = {"the", "a", "an", "not", "nie", "tak", "jak", "to", "że", "ze", "ci", "you", "your", "twoje", "twój"}
# messages worth asking the local model about (they talk about the user)
PERSONAL_RE = re.compile(r"\b(i am|i'm|i work|i live|my |i like|i prefer|i use|i have|call me|my name|"
                         r"na imi[eę]|moje imi[eę]|mów mi|mow mi|jestem|pracuję|pracuje|mieszkam|mój|moja|moje|mam |lubię|lubie|wolę|wole|używam|uzywam|nazywam się)\b", re.I)

LEARN_PROMPT = (
    "You keep a small memory about the user of a personal AI app. From the user's message below, extract "
    "facts about the USER that will still be true and useful in future conversations: name, job, company, "
    "location, family role, tools and devices they use, projects, preferences for how answers should look. "
    "Ignore one-off questions, the topic of the question itself, anything about other people's private data, "
    "passwords, keys, card numbers or health details. Write each fact as one short sentence in the user's "
    "language, starting with 'The user' or 'Użytkownik'. If the user says what their own first name is, "
    'also give it as "name". Answer with JSON only: {"facts": ["..."], "name": ""} (empty list / empty name '
    "if nothing durable).")
EPISODE_PROMPT = (
    "Summarize this conversation for the assistant's memory in one or two short sentences in the language "
    "of the conversation: what the user wanted and what was decided or delivered. No secrets, no greetings. "
    'Answer with JSON only: {"summary": "...", "keywords": ["...", "..."]}')


def now():
    return datetime.now(timezone.utc).isoformat()


def _ts(iso):
    try:
        return datetime.fromisoformat(iso.replace("Z", "+00:00")).timestamp()
    except (AttributeError, ValueError):
        return time.time()


# ---- storage -------------------------------------------------------------------------

def _default():
    return {"settings": {"enabled": True, "learn": True, "cloud": True, "episodes": True},
            "name": "", "place": "", "about": "", "facts": [], "episodes": []}


def load():
    try:
        data = json.loads(FILE.read_text())
    except (OSError, ValueError):
        return _default()
    base = _default()
    if not isinstance(data, dict):
        return base
    s = data.get("settings") if isinstance(data.get("settings"), dict) else {}
    base["settings"].update({k: bool(v) for k, v in s.items() if k in base["settings"]})
    base["about"] = str(data.get("about") or "")[:2000]
    base["name"] = clean_name(data.get("name"))
    base["place"] = str(data.get("place") or "").strip()[:80]
    base["facts"] = [f for f in data.get("facts") or [] if isinstance(f, dict) and f.get("text")]
    base["episodes"] = [e for e in data.get("episodes") or [] if isinstance(e, dict) and e.get("summary")]
    return base


def save(data):
    FILE.parent.mkdir(parents=True, exist_ok=True)
    tmp = FILE.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, indent=1, ensure_ascii=False))
    os.chmod(tmp, 0o600)
    os.replace(tmp, FILE)


# ---- text helpers --------------------------------------------------------------------

def _fold(text):
    t = unicodedata.normalize("NFKD", text.lower().replace("ł", "l"))
    return "".join(c for c in t if not unicodedata.combining(c))


def words(text):
    """Lower-case word stems (first 5 letters: crude, works for Polish and English)."""
    out = set()
    for w in re.findall(r"[a-z0-9][a-z0-9.+#-]*", _fold(text or "")):
        w = w.strip(".-")
        if len(w) < 3 or w in STOP:
            continue
        out.add(w[:5])
    return out


def similar(a, b):
    wa, wb = words(a), words(b)
    if not wa or not wb:
        return _fold(a).strip() == _fold(b).strip()
    return len(wa & wb) / len(wa | wb) >= 0.6


def salience(f, at=None):
    at = at or time.time()
    if f.get("pinned"):
        return 1.0
    days = max(0.0, (at - _ts(f.get("last_used") or f.get("created_at"))) / 86400)
    base = min(1.0, 0.5 + 0.1 * (f.get("uses") or 0)) if f.get("source") == "learned" else 1.0
    return base * math.pow(0.5, days / HALF_LIFE_DAYS)


# ---- changing memory -------------------------------------------------------------------

def _add_fact(data, text, source="you", pinned=False, conversation_id=None):
    text = " ".join(str(text).split())[:MAX_FACT].strip()
    if len(text) < 4:
        return None
    if not text.endswith((".", "!", "?")):
        text += "."
    for f in data["facts"]:
        if similar(f["text"], text):
            f.update(text=text, updated_at=now(), last_used=now())
            if source == "you":
                f["source"] = "you"
            f["pinned"] = f.get("pinned") or pinned
            return f
    f = {"id": uuid.uuid4().hex[:12], "text": text, "source": source, "pinned": pinned,
         "created_at": now(), "updated_at": now(), "last_used": None, "uses": 0,
         "conversation_id": conversation_id}
    data["facts"].append(f)
    if len(data["facts"]) > MAX_FACTS:        # drop the faintest learned ones
        data["facts"].sort(key=lambda x: (x.get("pinned") or x.get("source") == "you", salience(x)), reverse=True)
        del data["facts"][MAX_FACTS:]
    return f


def clean_name(value):
    name = " ".join(str(value or "").split())[:60].strip(" .,!?:;\"'")
    return name if re.fullmatch(r"[^\W\d_][\w' .-]{0,59}", name or "") else ""


def said_name(text):
    """'mam na imię Michał' / 'call me Pat' -> 'Michał' / 'Pat' (not in questions about the name)."""
    for m in NAME_RE.finditer(text or ""):
        words_ = m.group(1).split()
        if words_[0].lower() in NOT_NAMES:
            continue
        if len(words_) > 1 and (words_[1].lower() in NOT_NAMES or not words_[1][0].isupper()):
            words_ = words_[:1]
        name = clean_name(" ".join(words_))
        if name and name[0].isupper():
            return name
    return None


def set_name(name, source="you"):
    name = clean_name(name)
    if not name:
        return None
    with _lock:
        data = load()
        if not data["settings"]["enabled"] or (source != "you" and data["name"]):
            return None
        if data["name"] == name:
            return name
        data["name"] = name
        save(data)
    audit_log.record("memory.name", {"source": source})
    return name


def _sensitive(text):
    try:
        from app.services import router as routing
        return bool(routing.sensitive_findings(text))
    except Exception:  # noqa: BLE001
        return False


def explicit(text):
    """'remember that ...' / 'forget ...' at the start of a message. -> (kind, fact) or None."""
    m = REMEMBER_RE.match(text or "")
    if m:
        return "remember", (m.group(1) or m.group(2)).strip()
    m = FORGET_RE.match(text or "")
    if m:
        return "forget", (m.group(1) or m.group(2)).strip()
    return None


def apply_explicit(text, conversation_id=None):
    """Handles 'remember ...' / 'forget ...' right away (no model needed). -> note or None."""
    hit = explicit(text)
    if not hit:
        name = said_name(text)
        if name and set_name(name):
            return f"saved the user's name: {name}"
        return None
    kind, fact = hit
    with _lock:
        data = load()
        if not data["settings"]["enabled"]:
            return None
        if kind == "remember":
            if _sensitive(fact):
                return "not saved: it looks like a secret"
            f = _add_fact(data, fact, "you", pinned=False, conversation_id=conversation_id)
            save(data)
            audit_log.record("memory.remember", {"fact": f["id"] if f else None})
            return f"saved to memory: {f['text']}" if f else None
        q = words(fact)
        before = len(data["facts"])
        data["facts"] = [f for f in data["facts"]
                         if not (q and len(q & words(f["text"])) >= max(1, math.ceil(len(q) * 0.6)))]
        removed = before - len(data["facts"])
        save(data)
        audit_log.record("memory.forget", {"removed": removed})
        return f"forgot {removed} fact{'s' if removed != 1 else ''}" if removed else "nothing in memory matched"


# ---- using memory ------------------------------------------------------------------------

HOME_RE = re.compile(
    r"\b(?:lives?|living|based|located|resides?|home is)\s+(?:in\s+)?"
    r"([A-Z][\w'.-]*(?:[ -][A-Z][\w'.-]*){0,3}(?:,\s*[A-Z][\w .'-]{1,30})?)"
    r"|\bmieszka(?:m|sz)?\s+(?:w|we|na)\s+([A-ZĄĆĘŁŃÓŚŹŻ][\w'-]*(?:[ -][A-ZĄĆĘŁŃÓŚŹŻ][\w'-]*){0,3})")


def home_place():
    """The user's own town for weather questions that name no place: the "Home
    place" field, else a fact like "The user lives in Cedar Rapids"."""
    data = load()
    if not data["settings"]["enabled"]:
        return None
    if data.get("place"):
        return data["place"]
    texts = [f["text"] for f in data["facts"] if f.get("source") == "you"] + \
        [f["text"] for f in data["facts"] if f.get("source") != "you"] + [data["about"]]
    for t in texts:
        m = HOME_RE.search(t or "")
        if m:
            return (m.group(1) or m.group(2)).strip().rstrip(".")
    return None


def context(question, cloud=False, touch=True, exclude_conversation=None, exclude_task=None):
    """-> (text for the system message, info) with only what fits the question."""
    with _lock:
        data = load()
    s = data["settings"]
    if not s["enabled"] or (cloud and not s["cloud"]):
        return "", None
    q = words(question)
    at = time.time()
    lines, used, budget = [], [], BUDGET_CHARS
    if data["name"]:
        lines.append(f"The user's name: {data['name']}.")
    if data["about"].strip():
        about = data["about"].strip()[:1200]
        lines.append("About the user (written by them): " + about)
        budget -= len(about)
    scored = []
    for f in data["facts"]:
        overlap = len(q & words(f["text"]))
        sal = salience(f, at)
        if f.get("pinned"):
            score = 10 + overlap
        elif overlap:
            score = overlap * sal
        else:
            continue
        if not f.get("pinned") and sal < 0.05:
            continue
        scored.append((score, f))
    scored.sort(key=lambda x: x[0], reverse=True)
    facts = []
    for _, f in scored:
        if budget - len(f["text"]) < 0:
            break
        facts.append(f["text"])
        used.append(f["id"])
        budget -= len(f["text"]) + 3
    if facts:
        lines.append("What you know about the user:\n" + "\n".join("- " + t for t in facts))
    eps = []
    if s["episodes"] and q:
        for e in data["episodes"]:
            overlap = len(q & (words(e["summary"]) | {k[:5] for k in words(" ".join(e.get("keywords") or []))}))
            if overlap >= 2 or (overlap and len(q) <= 3):
                eps.append((overlap, e))
        eps.sort(key=lambda x: (x[0], x[1].get("at") or ""), reverse=True)
        picked = []
        for _, e in eps[:3]:
            if budget - len(e["summary"]) < 0:
                break
            picked.append(f"{(e.get('at') or '')[:10]}: {e['summary']}")
            budget -= len(e["summary"]) + 14
        if picked:
            lines.append("Earlier conversations that may matter:\n" + "\n".join("- " + p for p in picked))
        eps = picked
    history = ""
    if s["episodes"]:
        try:
            from app.services import recall
            history = recall.block(question, cloud=cloud, exclude_conversation=exclude_conversation,
                                   exclude_task=exclude_task)
        except Exception as exc:  # noqa: BLE001 - memory must never break an answer
            log.info("history recall skipped: %s", exc)
        if history:
            lines.append(history)
    if not lines:
        return "", None
    if used and touch:
        _touch(used)
    text = ("Memory about the user (use it only when it helps; never mention it unless asked; "
            "the user can change it on the Memory page):\n" + "\n\n".join(lines))
    return text, {"facts": len(facts), "episodes": len(eps), "about": bool(data["about"].strip()),
                  "name": bool(data["name"]), "history": bool(history)}


def _touch(ids):
    with _lock:
        data = load()
        for f in data["facts"]:
            if f["id"] in ids:
                f["uses"] = (f.get("uses") or 0) + 1
                f["last_used"] = now()
        save(data)


# ---- learning (local model only) ------------------------------------------------------------

async def _judge():
    if JUDGE is not None:
        return JUDGE, (lambda: None)
    from app.services.ai_gateway import research_judge
    # background: it never waits for the engine and a chat that needs it gets it first
    return await research_judge(None, None, False, background=True)


async def _ask(judge, messages):
    return await asyncio.wait_for(judge(messages), JUDGE_TIMEOUT)


def _busy():
    """True while someone is talking to the local engine (or did a moment ago)."""
    try:
        from app.services import ai_gateway
        return ai_gateway.chat_active or ai_gateway.quiet_for() < QUIET_SECONDS
    except Exception:  # noqa: BLE001
        return False


def _json(text):
    m = re.search(r"\{.*\}", text or "", re.S)
    if not m:
        return {}
    try:
        return json.loads(m.group(0))
    except ValueError:
        return {}


async def learn(user_text, conversation_id=None, history=None):
    """Runs after an answer: facts from the user's message(s), an episode for the conversation."""
    data = load()
    s = data["settings"]
    if not (s["enabled"] and s["learn"]):
        return {"facts": 0, "episode": False}
    texts = user_text if isinstance(user_text, list) else [user_text]
    texts = [t for t in texts if t and PERSONAL_RE.search(t) and not explicit(t) and not _sensitive(t)]
    user_text = "\n".join(texts)
    want_facts = bool(texts)
    # learning runs only in a quiet moment, so every run may refresh the note
    want_episode = bool(s["episodes"] and conversation_id and history and len(history) >= 2)
    if not (want_facts or want_episode):
        return {"facts": 0, "episode": False}
    judge, release = await _judge()
    if judge is None:
        return {"facts": 0, "episode": False}
    added, episode = 0, False
    try:
        if want_facts:
            out = _json(await _ask(judge, [{"role": "system", "content": LEARN_PROMPT},
                                           {"role": "user", "content": user_text[:4000]}]))
            facts = [str(f) for f in out.get("facts") or [] if isinstance(f, str)][:5]
            if isinstance(out.get("name"), str) and out["name"].strip() and not _sensitive(out["name"]):
                set_name(out["name"], source="learned")
            with _lock:
                data = load()
                for f in facts:
                    if not _sensitive(f) and _add_fact(data, f, "learned", conversation_id=conversation_id):
                        added += 1
                save(data)
        if want_episode:
            convo = "\n".join(f"{m.get('role')}: {str(m.get('content'))[:600]}" for m in history[-12:])
            out = _json(await _ask(judge, [{"role": "system", "content": EPISODE_PROMPT},
                                           {"role": "user", "content": convo[:7000]}]))
            summary = " ".join(str(out.get("summary") or "").split())[:400]
            if summary and not _sensitive(summary):
                with _lock:
                    data = load()
                    data["episodes"] = [e for e in data["episodes"] if e.get("conversation_id") != conversation_id]
                    data["episodes"].append({"id": uuid.uuid4().hex[:12], "conversation_id": conversation_id,
                                             "summary": summary, "at": now(),
                                             "keywords": [str(k)[:40] for k in out.get("keywords") or []][:8]})
                    del data["episodes"][:-MAX_EPISODES]
                    save(data)
                episode = True
    except Exception as exc:  # noqa: BLE001 - memory must never break chat
        log.info("memory learning skipped: %s", exc)
    finally:
        release()
    return {"facts": added, "episode": episode}


def learn_later(user_text, conversation_id=None):
    """Schedules learning for a quiet moment after the answer (one at a time). In a
    running voice chat each new turn moves it later, so the local engine is never
    taken away from the conversation; the messages of all those turns are kept."""
    key = conversation_id or ""
    waiting = _waiting.setdefault(key, {"texts": [], "task": None})
    waiting["texts"] = (waiting["texts"] + [user_text])[-12:]
    if waiting["task"] is not None and not waiting["task"].done():
        waiting["task"].cancel()

    async def run():
        await asyncio.sleep(LEARN_DELAY)
        started = time.monotonic()
        while _busy() and time.monotonic() - started < MAX_WAIT:
            await asyncio.sleep(POLL_SECONDS)
        if _waiting.get(key) is not waiting:
            return
        texts = waiting["texts"]
        _waiting.pop(key, None)
        history = None
        if conversation_id:
            try:
                from app.services import conversations as conv_store
                from uuid import UUID
                c = await conv_store.get_conversation(UUID(str(conversation_id)))
                history = [{"role": m["role"], "content": m["content"]} for m in c.get("messages") or []]
            except Exception:  # noqa: BLE001
                history = None
        async with _learn_lock():
            await learn(texts, conversation_id, history)
    try:
        task = asyncio.get_running_loop().create_task(run())
    except RuntimeError:
        _waiting.pop(key, None)
        return
    waiting["task"] = task
    _pending.add(task)
    task.add_done_callback(_pending.discard)


_LL = {}


def _learn_lock():
    loop = asyncio.get_running_loop()
    if loop not in _LL:
        _LL.clear()
        _LL[loop] = asyncio.Lock()
    return _LL[loop]


# ---- API ------------------------------------------------------------------------------------------

def _authorize(request: Request):
    from app.services.model_operations import authorize
    return authorize(request)


router = APIRouter(prefix="/api/v1/memory", tags=["memory"], dependencies=[Depends(_authorize)])


def _admin(request: Request):
    if (getattr(request.state, "principal", None) or {}).get("role", "admin") != "admin":
        raise HTTPException(403, "Only an admin can change the memory")


def view():
    data = load()
    at = time.time()
    facts = sorted(data["facts"], key=lambda f: (bool(f.get("pinned")), salience(f, at)), reverse=True)
    return {"settings": data["settings"], "name": data["name"], "place": data["place"],
            "home_place": home_place(), "about": data["about"],
            "facts": [{**f, "salience": round(salience(f, at), 2)} for f in facts],
            "episodes": sorted(data["episodes"], key=lambda e: e.get("at") or "", reverse=True)}


@router.get("")
async def get_memory(request: Request):
    _admin(request)
    return view()


class SettingsBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    enabled: bool | None = None
    learn: bool | None = None
    cloud: bool | None = None
    episodes: bool | None = None


@router.put("/settings")
async def put_settings(body: SettingsBody, request: Request):
    _admin(request)
    with _lock:
        data = load()
        data["settings"].update({k: v for k, v in body.model_dump().items() if v is not None})
        save(data)
    return view()


class AboutBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    about: str = Field(default="", max_length=2000)
    name: str | None = Field(default=None, max_length=60)
    place: str | None = Field(default=None, max_length=80)


@router.put("/about")
async def put_about(body: AboutBody, request: Request):
    _admin(request)
    with _lock:
        data = load()
        data["about"] = body.about.strip()
        if body.name is not None:
            data["name"] = clean_name(body.name)
        if body.place is not None:
            data["place"] = " ".join(body.place.split())[:80]
        save(data)
    return view()


class FactBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    text: str = Field(min_length=3, max_length=MAX_FACT)
    pinned: bool = False


@router.post("/facts", status_code=201)
async def post_fact(body: FactBody, request: Request):
    _admin(request)
    with _lock:
        data = load()
        _add_fact(data, body.text, "you", pinned=body.pinned)
        save(data)
    return view()


class FactUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    text: str | None = Field(default=None, min_length=3, max_length=MAX_FACT)
    pinned: bool | None = None


@router.patch("/facts/{fid}")
async def patch_fact(fid: str, body: FactUpdate, request: Request):
    _admin(request)
    with _lock:
        data = load()
        f = next((x for x in data["facts"] if x["id"] == fid), None)
        if not f:
            raise HTTPException(404, "No such fact")
        if body.text is not None:
            f.update(text=" ".join(body.text.split()), source="you", updated_at=now())
        if body.pinned is not None:
            f["pinned"] = body.pinned
        save(data)
    return view()


@router.delete("/facts/{fid}")
async def delete_fact(fid: str, request: Request):
    _admin(request)
    with _lock:
        data = load()
        data["facts"] = [f for f in data["facts"] if f["id"] != fid]
        save(data)
    return view()


@router.delete("/episodes/{eid}")
async def delete_episode(eid: str, request: Request):
    _admin(request)
    with _lock:
        data = load()
        data["episodes"] = [e for e in data["episodes"] if e["id"] != eid]
        save(data)
    return view()


@router.delete("")
async def wipe(request: Request):
    _admin(request)
    with _lock:
        data = load()
        save({**_default(), "settings": data["settings"]})
    audit_log.record("memory.wipe", {})
    return view()


class PreviewBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    question: str = Field(min_length=1, max_length=4000)
    cloud: bool = False


@router.post("/preview")
async def preview(body: PreviewBody, request: Request):
    """What would go into the system message for this question."""
    _admin(request)
    text, info = context(body.question, body.cloud, touch=False)
    return {"text": text, "info": info}
