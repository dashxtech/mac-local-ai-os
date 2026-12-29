import json
import re
from uuid import uuid4

from fastapi import HTTPException

from app.services.conversation_store import database
from app.services.conversations import (
    find_conversation,
    timestamp,
)


import time

# Assistant messages a request in this process is still writing (id -> start time).
# A 'streaming' row that is not here (its request died before it could finish,
# e.g. the browser hung up at the wrong moment) must not block the conversation.
LIVE = {}
GRACE_SECONDS = 20            # a new turn's request is still starting
MAX_LIVE_SECONDS = 15 * 60    # nothing streams this long


def _is_live(mid):
    started = LIVE.get(mid)
    return started is not None and time.monotonic() - started < MAX_LIVE_SECONDS


def done(mid):
    LIVE.pop(str(mid), None)


MAX_MESSAGES = 512
MAX_CONTEXT_CHARS = 4_000_000
MAX_MESSAGE_CHARS = 2_000_000

FINAL_STATUSES = {
    "complete",
    "cancelled",
    "failed",
    "interrupted",
}


# An answer that ran into a loop ("https, https, https, ..." for thousands of words)
# teaches a small model to loop again. It stays as it is in the saved chat, but the
# model gets it back shortened: a stretch of at least LOOP_WINDOW words made of
# LOOP_DISTINCT or fewer different ones keeps its first few words.
WORD_RE = re.compile(r"[^\W\d_]\w*")
LOOP_WINDOW, LOOP_DISTINCT, LOOP_KEEP = 40, 4, 3


def shorten_loops(text):
    words = list(WORD_RE.finditer(text))
    counts, spans = {}, []
    for i, word in enumerate(words):
        key = word[0].lower()
        counts[key] = counts.get(key, 0) + 1
        if i >= LOOP_WINDOW:
            old = words[i - LOOP_WINDOW][0].lower()
            counts[old] -= 1
            if not counts[old]:
                del counts[old]
        first = i - LOOP_WINDOW + 1
        if first >= 0 and len(counts) <= LOOP_DISTINCT:
            if spans and first <= spans[-1][1]:
                spans[-1][1] = i
            else:
                spans.append([first, i])
    for first, last in reversed(spans):
        run = [w[0].lower() for w in words[first:last + 1]]
        while run.count(run[-1]) == 1:        # normal words around the loop stay
            run.pop()
            last -= 1
        while run.count(run[0]) == 1:
            run.pop(0)
            first += 1
        text = text[:words[first + LOOP_KEEP - 1].end()] + " …" + text[words[last].end():]
    return text


def _age(iso):
    from datetime import datetime, timezone
    try:
        at = datetime.fromisoformat(str(iso).replace("Z", "+00:00"))
    except ValueError:
        return float("inf")
    if at.tzinfo is None:
        at = at.replace(tzinfo=timezone.utc)
    return (datetime.now(timezone.utc) - at).total_seconds()


def automatic_title(prompt):
    title = " ".join(prompt.split())

    if len(title) > 80:
        title = title[:77].rstrip() + "..."

    return title or "New conversation"


async def begin_turn(
    conversation_id,
    prompt,
    model,
    temperature,
    max_tokens,
    provider="splash",
    extra_settings=None,
):
    cid = str(conversation_id)

    if not prompt.strip():
        raise HTTPException(422, "Message cannot be empty")

    if len(prompt) > MAX_MESSAGE_CHARS:
        raise HTTPException(413, "Message too large")

    user_id = str(uuid4())
    assistant_id = str(uuid4())
    now = timestamp()

    async with database() as db:
        await db.execute("BEGIN IMMEDIATE")

        conversation = await find_conversation(db, cid)

        async with db.execute(
            """
            SELECT id, updated_at
            FROM messages
            WHERE conversation_id = ?
              AND status = 'streaming'
            """,
            (cid,),
        ) as cursor:
            streaming = await cursor.fetchall()

        stale = [row[0] for row in streaming
                 if not _is_live(row[0]) and _age(row[1]) > GRACE_SECONDS]
        if len(stale) < len(streaming):
            raise HTTPException(
                409,
                "Conversation already generating",
            )
        for mid in stale:
            await db.execute(
                "UPDATE messages SET status = 'interrupted', updated_at = ? "
                "WHERE id = ? AND status = 'streaming'",
                (timestamp(), mid),
            )

        async with db.execute(
            """
            SELECT role, content
            FROM messages
            WHERE conversation_id = ?
              AND status = 'complete'
              AND content != ''
            ORDER BY position
            LIMIT ?
            """,
            (cid, MAX_MESSAGES),
        ) as cursor:
            rows = await cursor.fetchall()

        history = [
            {
                "role": row["role"],
                "content": shorten_loops(row["content"]) if row["role"] == "assistant"
                else row["content"],
            }
            for row in rows
        ]

        history.append({
            "role": "user",
            "content": prompt,
        })

        if len(history) > MAX_MESSAGES:
            raise HTTPException(
                413,
                "Conversation message limit reached",
            )

        if sum(
            len(m["content"]) for m in history
        ) > MAX_CONTEXT_CHARS:
            raise HTTPException(
                413,
                "Conversation context too large",
            )

        async with db.execute(
            """
            SELECT COALESCE(MAX(position), -1) + 1
            FROM messages
            WHERE conversation_id = ?
            """,
            (cid,),
        ) as cursor:
            position = (await cursor.fetchone())[0]

        await db.executemany(
            """
            INSERT INTO messages (
                id,
                conversation_id,
                position,
                role,
                content,
                status,
                provider,
                model,
                created_at,
                updated_at
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            [
                (
                    user_id,
                    cid,
                    position,
                    "user",
                    prompt,
                    "complete",
                    None,
                    None,
                    now,
                    now,
                ),
                (
                    assistant_id,
                    cid,
                    position + 1,
                    "assistant",
                    "",
                    "streaming",
                    provider,
                    model,
                    now,
                    now,
                ),
            ],
        )

        title = conversation["title"]

        if position == 0 and title == "New conversation":
            title = automatic_title(prompt)

        settings = json.dumps({
            "temperature": temperature,
            "max_tokens": max_tokens,
            **(extra_settings or {}),
        })

        await db.execute(
            """
            UPDATE conversations
            SET title = ?,
                provider = ?,
                model = ?,
                settings_json = ?,
                updated_at = ?
            WHERE id = ?
            """,
            (
                title,
                provider,
                model,
                settings,
                now,
                cid,
            ),
        )

        await db.commit()

    LIVE[assistant_id] = time.monotonic()

    return {
        "conversation_id": cid,
        "user_message_id": user_id,
        "assistant_message_id": assistant_id,
        "messages": history,
        "title": title,
    }


async def save_response(
    conversation_id,
    message_id,
    content,
    status="streaming",
    stats=None,
    reasoning="",
):
    if status not in FINAL_STATUSES | {"streaming"}:
        raise ValueError("Invalid message status")

    if len(content) > MAX_MESSAGE_CHARS:
        raise ValueError("Response exceeds storage limit")

    reasoning = reasoning[-MAX_MESSAGE_CHARS:]

    cid = str(conversation_id)
    mid = str(message_id)
    now = timestamp()

    stats_json = json.dumps(
        stats or {},
        allow_nan=False,
    )

    async with database() as db:
        await db.execute("BEGIN IMMEDIATE")

        cursor = await db.execute(
            """
            UPDATE messages
            SET content = ?,
                reasoning = ?,
                status = ?,
                stats_json = ?,
                updated_at = ?
            WHERE id = ?
              AND conversation_id = ?
              AND role = 'assistant'
              AND status = 'streaming'
            """,
            (
                content,
                reasoning,
                status,
                stats_json,
                now,
                mid,
                cid,
            ),
        )

        if cursor.rowcount != 1:
            raise RuntimeError(
                "Active assistant message not found"
            )

        await db.execute(
            """
            UPDATE conversations
            SET updated_at = ?
            WHERE id = ?
            """,
            (now, cid),
        )

        await db.commit()


async def checkpoint_response(
    conversation_id,
    message_id,
    content,
    stats=None,
    reasoning="",
):
    await save_response(
        conversation_id,
        message_id,
        content,
        status="streaming",
        stats=stats,
        reasoning=reasoning,
    )


async def finalize_response(
    conversation_id,
    message_id,
    content,
    status,
    stats=None,
    reasoning="",
):
    if status not in FINAL_STATUSES:
        raise ValueError("Invalid final status")

    try:
        await save_response(
            conversation_id,
            message_id,
            content,
            status=status,
            stats=stats,
            reasoning=reasoning,
        )
    finally:
        done(message_id)


async def last_user_text(conversation_id):
    """[the user's last saved message], or [] in a new conversation."""
    async with database() as db:
        async with db.execute(
            "SELECT content FROM messages WHERE conversation_id = ? AND role = 'user' "
            "ORDER BY position DESC LIMIT 1", (str(conversation_id),),
        ) as cursor:
            return [row["content"] for row in await cursor.fetchall()]


async def history_text(conversation_id):
    """All saved message text of a conversation (for privacy checks)."""
    async with database() as db:
        async with db.execute(
            """
            SELECT content
            FROM messages
            WHERE conversation_id = ?
            ORDER BY position
            """,
            (str(conversation_id),),
        ) as cursor:
            rows = await cursor.fetchall()

    return "\n".join(row["content"] for row in rows)
