""""What did we do yesterday / last week?": the app's own history by date.

Episodes in Personal Memory only cover conversations the local model has
summarized. This reads the real history instead: chats (title + first
question) and agent jobs (top-level tasks) in the time window the question
names, so the assistant and the agents can answer it from facts. Only titles
and the first question go into the prompt, never whole answers.
"""
import re
import sqlite3
import unicodedata
from datetime import datetime, timedelta, timezone

MAX_ITEMS = 25
MAX_CHARS = 2600
ITEM_CHARS = 160

ACTIVITY_RE = re.compile(
    r"\b(robil|zrobil|rozmawial|pytal|zadawal|pracowal|gadal|omawial|szukal|sprawdzal|dzial|"
    r"did we|we did|did i|i asked|we talk|we talked|talked|we worked|worked on|we discuss|discussed|"
    r"we do|have we|i ask|zadani|job|jobs|task|tasks|rozmow|conversation|chat|historia|history|activity)", re.I)


def _fold(text):
    t = unicodedata.normalize("NFKD", (text or "").lower().replace("ł", "l"))
    return "".join(c for c in t if not unicodedata.combining(c))


def window(question, now=None):
    """-> (start, end, label) in local time, or None when the question names no time."""
    q = _fold(question)
    if not ACTIVITY_RE.search(q):
        return None
    now = (now or datetime.now().astimezone())
    day = now.replace(hour=0, minute=0, second=0, microsecond=0)
    m = re.search(r"\b(\d{1,2})\s*(?:dni|dnia|days?)\s*(?:temu|ago)\b", q)
    if m and 1 <= int(m.group(1)) <= 60:
        n = int(m.group(1))
        return day - timedelta(days=n), day - timedelta(days=n - 1), f"{n} days ago"
    if re.search(r"\b(przedwczoraj|day before yesterday)\b", q):
        return day - timedelta(days=2), day - timedelta(days=1), "the day before yesterday"
    if re.search(r"\b(wczoraj|yesterday)\b", q):
        return day - timedelta(days=1), day, "yesterday"
    if re.search(r"\b(dzisiaj|dzis|today|this morning|rano)\b", q):
        return day, now + timedelta(minutes=1), "today"
    if re.search(r"\b(tydzien temu|tygodniu temu|a week ago|week ago)\b", q):
        return day - timedelta(days=9), day - timedelta(days=5), "about a week ago"
    if re.search(r"\b(zeszl\w* tydz\w*|zeszlym tygodniu|poprzedni\w* tydz\w*|poprzednim tygodniu|last week)\b", q):
        monday = day - timedelta(days=day.weekday())
        return monday - timedelta(days=7), monday, "last week"
    if re.search(r"\b(w tym tygodniu|ten tydzien|this week)\b", q):
        return day - timedelta(days=day.weekday()), now + timedelta(minutes=1), "this week"
    if re.search(r"\b(miesiac temu|zeszl\w* miesiac\w*|zeszlym miesiacu|last month|a month ago)\b", q):
        first = day.replace(day=1)
        prev = (first - timedelta(days=1)).replace(day=1)
        return prev, first, "last month"
    if re.search(r"\b(ostatnio|ostatnie dni|ostatnich dniach|ostatni tydzien|ostatnim tygodniu|recently|lately|"
                 r"past few days|last few days|past week|last 7 days)\b", q):
        return day - timedelta(days=7), now + timedelta(minutes=1), "in the last 7 days"
    return None


def _utc(d):
    return d.astimezone(timezone.utc).isoformat()


def _local(iso):
    try:
        d = datetime.fromisoformat(iso)
    except (TypeError, ValueError):
        return ""
    if d.tzinfo is None:
        d = d.replace(tzinfo=timezone.utc)
    return d.astimezone().strftime("%Y-%m-%d %H:%M")


def _short(text, n=ITEM_CHARS):
    text = re.sub(r"<image\b[^>]*/>", "[picture]", text or "")
    text = " ".join(text.split())
    return text if len(text) <= n else text[:n - 1].rstrip() + "…"


def chats(start, end, cloud=False):
    """Conversations active in the window: [{at, kind, title, question, engine}]."""
    from app.services import conversation_store, reuse
    try:
        con = sqlite3.connect(f"file:{conversation_store.DB_PATH}?mode=ro", uri=True, timeout=2)
        try:
            rows = con.execute(
                "SELECT c.id, c.title, MIN(m.created_at), "
                " (SELECT content FROM messages u WHERE u.conversation_id=c.id AND u.role='user' "
                "  AND u.created_at >= ? ORDER BY u.position LIMIT 1), "
                " (SELECT provider FROM messages a WHERE a.conversation_id=c.id AND a.role='assistant' "
                "  AND a.provider IS NOT NULL ORDER BY a.position DESC LIMIT 1), COUNT(*) "
                "FROM conversations c JOIN messages m ON m.conversation_id=c.id AND m.role='user' "
                "WHERE m.created_at >= ? AND m.created_at < ? GROUP BY c.id ORDER BY MIN(m.created_at) LIMIT 200",
                (_utc(start), _utc(start), _utc(end))).fetchall()
        finally:
            con.close()
    except sqlite3.Error:
        return []
    out = []
    for cid, title, at, question, provider, count in rows:
        if cloud and provider not in reuse.CLOUD_CLIS:
            continue    # a private local chat stays off cloud prompts
        out.append({"at": at, "kind": "chat", "title": title or "", "question": question or "",
                    "engine": provider or "", "count": count, "id": cid})
    return out


def jobs(start, end, cloud=False):
    """Agent jobs (top-level tasks) started in the window."""
    from app.agents import store
    from app.services import reuse
    try:
        agents = {a["id"]: a for a in store.list_agents()}
        rows = store.q("SELECT id, agent_id, title, input, status, created_at, finished_at FROM tasks "
                       "WHERE parent_id IS NULL AND created_at >= ? AND created_at < ? "
                       "ORDER BY created_at LIMIT 200", (_utc(start), _utc(end)))
    except Exception:  # noqa: BLE001 - recall must never break an answer
        return []
    out = []
    for r in rows:
        agent = agents.get(r["agent_id"]) or {}
        if cloud and agent.get("provider") not in reuse.CLOUD_CLIS:
            continue
        out.append({"at": r["created_at"], "kind": "job", "title": r["title"], "question": r["input"],
                    "agent": agent.get("name") or r["agent_id"], "status": r["status"], "id": r["id"]})
    return out


def block(question, cloud=False, exclude_conversation=None, exclude_task=None, now=None):
    """Text for the system message, or "" when the question asks about no time span."""
    span = window(question, now)
    if not span:
        return ""
    start, end, label = span
    items = [c for c in chats(start, end, cloud) if c["id"] != exclude_conversation]
    items += [j for j in jobs(start, end, cloud) if j["id"] != exclude_task]
    items.sort(key=lambda x: x["at"] or "")
    head = (f"The app's own history {label} ({start.strftime('%Y-%m-%d')} to "
            f"{(end - timedelta(seconds=1)).strftime('%Y-%m-%d')}, local time). Use it to answer what the user "
            "and the assistant or agents did then; say plainly when it is empty:")
    if not items:
        return head + "\n- nothing recorded in that time."
    lines, used = [], len(head)
    for x in items[-MAX_ITEMS:]:
        what = _short(x["question"] or x["title"])
        if x["kind"] == "chat":
            extra = f", {x['count']} questions" if x["count"] > 1 else ""
            line = f"- {_local(x['at'])} chat{extra}: {what}"
        else:
            line = f"- {_local(x['at'])} agent job by {x['agent']} ({x['status']}): {what}"
        if used + len(line) > MAX_CHARS:
            break
        lines.append(line)
        used += len(line) + 1
    more = len(items) - len(lines)
    if more > 0:
        lines.append(f"- and {more} earlier item{'s' if more != 1 else ''} not listed.")
    return head + "\n" + "\n".join(lines)
