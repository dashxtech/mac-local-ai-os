import json
from datetime import datetime, timezone
from uuid import uuid4, UUID

from fastapi import (
    APIRouter,
    Depends,
    HTTPException,
    Query,
    Response,
)
from pydantic import BaseModel, ConfigDict, Field

from app.services.conversation_store import database
from app.services.model_operations import authorize

router = APIRouter(
    prefix="/api/v1/ai/conversations",
    tags=["conversations"],
    dependencies=[Depends(authorize)],
)


def timestamp():
    return datetime.now(timezone.utc).isoformat(
        timespec="milliseconds"
    ).replace("+00:00", "Z")


class ConversationCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    title: str = Field(
        default="New conversation",
        min_length=1,
        max_length=200,
    )
    model: str = Field(
        min_length=1,
        max_length=512,
    )
    temperature: float = Field(
        default=0.6,
        ge=0,
        le=2,
    )
    max_tokens: int = Field(
        default=8192,
        ge=1,
        le=32768,
    )


class ConversationRename(BaseModel):
    model_config = ConfigDict(extra="forbid")

    title: str = Field(
        min_length=1,
        max_length=200,
    )


def normalize_title(title):
    title = " ".join(title.split())

    if not title:
        raise HTTPException(
            status_code=422,
            detail="Conversation title cannot be empty",
        )

    return title


def serialize_conversation(row):
    item = dict(row)

    item["settings"] = json.loads(
        item.pop("settings_json")
    )

    return item


def serialize_message(row):
    item = dict(row)

    item["stats"] = json.loads(
        item.pop("stats_json")
    )

    return item


async def find_conversation(db, conversation_id):
    async with db.execute(
        """
        SELECT *
        FROM conversations
        WHERE id = ?
        """,
        (str(conversation_id),),
    ) as cursor:
        row = await cursor.fetchone()

    if row is None:
        raise HTTPException(
            status_code=404,
            detail="Conversation not found",
        )

    return row


@router.get("")
async def list_conversations(
    q: str = Query(default="", max_length=200),
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
):
    q = q.strip()

    async with database() as db:
        async with db.execute(
            """
            SELECT
                c.*,
                (
                    SELECT COUNT(*)
                    FROM messages m
                    WHERE m.conversation_id = c.id
                ) AS message_count
            FROM conversations c
            WHERE (
                ? = ''
                OR instr(lower(c.title), lower(?)) > 0
                OR EXISTS (
                    SELECT 1
                    FROM messages m
                    WHERE m.conversation_id = c.id
                    AND instr(
                        lower(m.content),
                        lower(?)
                    ) > 0
                )
            )
            ORDER BY c.updated_at DESC, c.id DESC
            LIMIT ? OFFSET ?
            """,
            (q, q, q, limit + 1, offset),
        ) as cursor:
            rows = await cursor.fetchall()

    return {
        "conversations": [
            serialize_conversation(row)
            for row in rows[:limit]
        ],
        "limit": limit,
        "offset": offset,
        "has_more": len(rows) > limit,
    }


@router.post("", status_code=201)
async def create_conversation(
    request: ConversationCreate,
):
    conversation_id = str(uuid4())
    now = timestamp()
    title = normalize_title(request.title)
    model = request.model.strip()

    if not model:
        raise HTTPException(
            status_code=422,
            detail="Model cannot be empty",
        )

    settings = {
        "temperature": request.temperature,
        "max_tokens": request.max_tokens,
    }

    async with database() as db:
        await db.execute(
            """
            INSERT INTO conversations (
                id,
                title,
                provider,
                model,
                settings_json,
                created_at,
                updated_at
            )
            VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (
                conversation_id,
                title,
                "splash",
                model,
                json.dumps(settings),
                now,
                now,
            ),
        )

        row = await find_conversation(
            db,
            conversation_id,
        )

        await db.commit()

    return {
        **serialize_conversation(row),
        "messages": [],
    }


@router.get("/{conversation_id}")
async def get_conversation(
    conversation_id: UUID,
):
    async with database() as db:
        await db.execute("BEGIN")

        row = await find_conversation(
            db,
            conversation_id,
        )

        async with db.execute(
            """
            SELECT *
            FROM messages
            WHERE conversation_id = ?
            ORDER BY position
            """,
            (str(conversation_id),),
        ) as cursor:
            messages = await cursor.fetchall()

        parent = None
        if row["parent_id"]:
            async with db.execute(
                "SELECT id, title FROM conversations WHERE id = ?",
                (row["parent_id"],),
            ) as cursor:
                found = await cursor.fetchone()
            parent = dict(found) if found else None

        await db.commit()

    return {
        **serialize_conversation(row),
        "parent": parent,
        "messages": [
            serialize_message(message)
            for message in messages
        ],
    }


@router.patch("/{conversation_id}")
async def rename_conversation(
    conversation_id: UUID,
    request: ConversationRename,
):
    title = normalize_title(request.title)

    async with database() as db:
        await db.execute("BEGIN IMMEDIATE")

        await find_conversation(
            db,
            conversation_id,
        )

        await db.execute(
            """
            UPDATE conversations
            SET title = ?, updated_at = ?
            WHERE id = ?
            """,
            (
                title,
                timestamp(),
                str(conversation_id),
            ),
        )

        row = await find_conversation(
            db,
            conversation_id,
        )

        await db.commit()

    return serialize_conversation(row)


@router.delete(
    "/{conversation_id}",
    status_code=204,
)
async def delete_conversation(
    conversation_id: UUID,
):
    async with database() as db:
        await db.execute("BEGIN IMMEDIATE")

        await find_conversation(
            db,
            conversation_id,
        )

        async with db.execute(
            """
            SELECT 1
            FROM messages
            WHERE conversation_id = ?
            AND status = 'streaming'
            LIMIT 1
            """,
            (str(conversation_id),),
        ) as cursor:
            active = await cursor.fetchone()

        if active:
            raise HTTPException(
                status_code=409,
                detail="Conversation has an active generation",
            )

        await db.execute(
            """
            DELETE FROM conversations
            WHERE id = ?
            """,
            (str(conversation_id),),
        )

        await db.commit()

    return Response(status_code=204)


class MessageRef(BaseModel):
    model_config = ConfigDict(extra="forbid")

    message_id: UUID
    # branch only: keep the message itself in the copy (True) or stop just before it
    include: bool = False


async def _message_position(db, conversation_id, message_id):
    async with db.execute(
        "SELECT position FROM messages WHERE id = ? AND conversation_id = ?",
        (str(message_id), str(conversation_id)),
    ) as cursor:
        row = await cursor.fetchone()
    if row is None:
        raise HTTPException(404, "Message not found in this conversation")
    return row["position"]


async def _refuse_if_streaming(db, conversation_id):
    async with db.execute(
        "SELECT 1 FROM messages WHERE conversation_id = ? AND status = 'streaming' LIMIT 1",
        (str(conversation_id),),
    ) as cursor:
        if await cursor.fetchone():
            raise HTTPException(409, "Conversation is still generating")


@router.post("/{conversation_id}/rewind")
async def rewind_conversation(conversation_id: UUID, request: MessageRef):
    """Remove a message and everything after it (regenerate / edit a prompt in place)."""
    async with database() as db:
        await db.execute("BEGIN IMMEDIATE")
        await find_conversation(db, conversation_id)
        await _refuse_if_streaming(db, conversation_id)
        position = await _message_position(db, conversation_id, request.message_id)
        cursor = await db.execute(
            "DELETE FROM messages WHERE conversation_id = ? AND position >= ?",
            (str(conversation_id), position),
        )
        removed = cursor.rowcount
        await db.execute(
            "UPDATE conversations SET updated_at = ? WHERE id = ?",
            (timestamp(), str(conversation_id)),
        )
        await db.commit()
    return {"removed": removed}


@router.post("/{conversation_id}/branch", status_code=201)
async def branch_conversation(conversation_id: UUID, request: MessageRef):
    """Copy the conversation up to a message into a new conversation; the original stays."""
    async with database() as db:
        await db.execute("BEGIN IMMEDIATE")
        source = await find_conversation(db, conversation_id)
        position = await _message_position(db, conversation_id, request.message_id)
        limit = position + 1 if request.include else position
        async with db.execute(
            """
            SELECT * FROM messages
            WHERE conversation_id = ? AND position < ? AND status != 'streaming'
            ORDER BY position
            """,
            (str(conversation_id), limit),
        ) as cursor:
            rows = await cursor.fetchall()

        new_id = str(uuid4())
        now = timestamp()
        title = source["title"]
        if not title.startswith("Branch: "):
            title = "Branch: " + title
        await db.execute(
            """
            INSERT INTO conversations (id, title, provider, model, settings_json,
                                       created_at, updated_at, parent_id)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (new_id, title[:200], source["provider"], source["model"],
             source["settings_json"], now, now, str(conversation_id)),
        )
        await db.executemany(
            """
            INSERT INTO messages (id, conversation_id, position, role, content, reasoning,
                                  status, provider, model, stats_json, created_at, updated_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            [
                (str(uuid4()), new_id, i, r["role"], r["content"], r["reasoning"],
                 r["status"], r["provider"], r["model"], r["stats_json"],
                 r["created_at"], r["updated_at"])
                for i, r in enumerate(rows)
            ],
        )
        row = await find_conversation(db, new_id)
        await db.commit()
    return {**serialize_conversation(row), "copied": len(rows)}
