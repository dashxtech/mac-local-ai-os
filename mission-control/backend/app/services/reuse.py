"""Repeat questions: start from the earlier answer, check only what changed.

When the same (or nearly the same) question was answered in the last 48
hours, its answer is given to the engine as a baseline with the time it was
made. The engine then checks what is new since then and keeps what still
holds, instead of redoing the whole research. Saves time and tokens.
"""
import re
import sqlite3
import unicodedata
from datetime import datetime, timedelta, timezone

HOURS = 48
CLOUD_CLIS = ("claude_code", "codex", "antigravity", "grok")
MIN_SIMILARITY = 0.6
MAX_BASELINE_CHARS = 12_000
STOP = set("""a an and are as at be by can could do does for from give have how i in is it me my of on or
please the this to was what when where which who why will with you your
ai aby albo ale bo by co czy do i ja jak jaka jakie jest lub mi mnie na nie o od po prosze sie sa ta tak
te to tu w we z za ze""".split())


def worth_reusing(text):
    """Only fact-finding questions (research, CVEs, news): not tasks that make or change things."""
    from app.services import router
    return router.suggest_mode(text, {}, deep=False)[0] == "quick"


def words(text):
    t = unicodedata.normalize("NFKD", (text or "").lower())
    t = "".join(ch for ch in t if not unicodedata.combining(ch)).replace("ł", "l")
    t = re.sub(r"<image\b[^>]*/>", " ", t)
    return {w for w in re.findall(r"[a-z0-9][a-z0-9.\-]{1,}", t) if w not in STOP}


def similarity(a, b):
    wa, wb = words(a), words(b)
    if not wa or not wb:
        return 0.0
    return len(wa & wb) / len(wa | wb)


def _when(iso):
    try:
        d = datetime.fromisoformat(iso)
        return d if d.tzinfo else d.replace(tzinfo=timezone.utc)
    except (TypeError, ValueError):
        return None


def best(question, candidates, now=None):
    """candidates: [{"question", "answer", "at", ...}] -> the most similar recent one or None."""
    now = now or datetime.now(timezone.utc)
    top, score = None, MIN_SIMILARITY
    for c in candidates:
        at = _when(c.get("at"))
        if not at or now - at > timedelta(hours=HOURS) or not (c.get("answer") or "").strip():
            continue
        s = similarity(question, c.get("question"))
        if s >= score and (top is None or s > score or at > _when(top["at"])):
            top, score = {**c, "similarity": round(s, 2)}, s
    return top


def from_tasks(question, agent_id=None, exclude=None, cloud=False):
    """The best earlier finished job (top-level task) for this question. For a cloud
    engine only jobs led by an agent on a cloud CLI count (no local-only text leaks)."""
    from app.agents import store
    on_cloud = {a["id"] for a in store.list_agents() if a.get("provider") in CLOUD_CLIS}
    rows = store.q("SELECT id, agent_id, input, result, finished_at FROM tasks WHERE parent_id IS NULL "
                   "AND status='completed' AND result IS NOT NULL AND finished_at > ? ORDER BY finished_at DESC LIMIT 200",
                   ((datetime.now(timezone.utc) - timedelta(hours=HOURS)).isoformat(),))
    cands = [{"question": r["input"], "answer": r["result"], "at": r["finished_at"], "id": r["id"], "kind": "task"}
             for r in rows if r["id"] != exclude and (agent_id is None or r["agent_id"] == agent_id)
             and (not cloud or r["agent_id"] in on_cloud)]
    return best(question, cands)


def from_chats(question, exclude_conversation=None, cloud=False):
    """The best earlier chat answer (user question + the complete answer after it).
    For a cloud engine only answers that a cloud CLI gave are used, so text from a
    private local chat never goes to the cloud this way."""
    from app.services import conversation_store
    since = (datetime.now(timezone.utc) - timedelta(hours=HOURS)).isoformat()
    try:
        con = sqlite3.connect(f"file:{conversation_store.DB_PATH}?mode=ro", uri=True, timeout=2)
        try:
            rows = con.execute(
                "SELECT u.content, a.content, a.updated_at, a.conversation_id, a.provider FROM messages a "
                "JOIN messages u ON u.conversation_id = a.conversation_id AND u.position = a.position - 1 "
                "WHERE a.role='assistant' AND u.role='user' AND a.status='complete' AND a.updated_at > ? "
                "ORDER BY a.updated_at DESC LIMIT 300", (since,)).fetchall()
        finally:
            con.close()
    except sqlite3.Error:
        return None
    cands = [{"question": q, "answer": a, "at": at, "id": cid, "kind": "chat"}
             for q, a, at, cid, prov in rows
             if cid != exclude_conversation and (not cloud or prov in CLOUD_CLIS)]
    return best(question, cands)


def from_anywhere(question, exclude_conversation=None, cloud=False):
    """Best of earlier chat answers and earlier agent jobs (the newest wins a tie)."""
    found = [x for x in (from_chats(question, exclude_conversation, cloud),
                         from_tasks(question, cloud=cloud)) if x]
    return max(found, key=lambda x: (x["similarity"], x["at"])) if found else None


def local_time(iso):
    at = _when(iso)
    return at.astimezone().strftime("%d %B, %H:%M") if at else ""


def block(prev):
    """Text added for the engine: the earlier answer as a baseline."""
    answer = prev["answer"].strip()
    if len(answer) > MAX_BASELINE_CHARS:
        answer = answer[:MAX_BASELINE_CHARS] + "\n… [earlier answer shortened]"
    return ("\n\n[Earlier answer to a very similar question, made " + local_time(prev["at"])
            + ". Use it as a baseline: do not redo the whole research. Check what is new or changed since then "
            "(new or updated advisories, versions, fixes, news) and confirm the key facts still hold. Right after "
            "the title (if you write one), add one line \"Updated from the earlier answer of " + local_time(prev["at"])
            + "\" and a short \"What's new since then\" section (say \"nothing new found\" if so), then the full, "
            "updated answer.]\n<earlier_answer>\n" + answer + "\n</earlier_answer>")


def info(prev):
    return {"id": prev["id"], "source": prev["kind"], "at": prev["at"], "when": local_time(prev["at"]),
            "question": (prev["question"] or "")[:300], "similarity": prev["similarity"]}
