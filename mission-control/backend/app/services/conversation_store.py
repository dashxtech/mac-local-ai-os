import os
import stat
from pathlib import Path
from contextlib import asynccontextmanager

import aiosqlite

from app.core.config import DATA_DIR

DB_PATH = DATA_DIR / "conversations.sqlite3"
SCHEMA_VERSION = 3

SCHEMA = """
CREATE TABLE IF NOT EXISTS conversations (
    id TEXT PRIMARY KEY,
    title TEXT NOT NULL DEFAULT 'New conversation',
    provider TEXT NOT NULL DEFAULT 'splash',
    model TEXT NOT NULL,
    settings_json TEXT NOT NULL DEFAULT '{}',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    parent_id TEXT
);

CREATE TABLE IF NOT EXISTS messages (
    id TEXT PRIMARY KEY,
    conversation_id TEXT NOT NULL,
    position INTEGER NOT NULL,
    role TEXT NOT NULL
        CHECK(role IN ('system', 'user', 'assistant')),
    content TEXT NOT NULL DEFAULT '',
    reasoning TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'complete'
        CHECK(status IN (
            'streaming',
            'complete',
            'cancelled',
            'failed',
            'interrupted'
        )),
    provider TEXT,
    model TEXT,
    stats_json TEXT NOT NULL DEFAULT '{}',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    FOREIGN KEY(conversation_id)
        REFERENCES conversations(id)
        ON DELETE CASCADE,
    UNIQUE(conversation_id, position)
);

CREATE INDEX IF NOT EXISTS idx_conversations_updated
    ON conversations(updated_at DESC);

CREATE INDEX IF NOT EXISTS idx_messages_conversation
    ON messages(conversation_id, position);
"""

# (target_version, SQL) applied in order to older databases.
MIGRATIONS = [
    (2, "ALTER TABLE messages ADD COLUMN reasoning TEXT NOT NULL DEFAULT '';"),
    # branches: a conversation copied from another one up to a message
    (3, "ALTER TABLE conversations ADD COLUMN parent_id TEXT;"),
]


def prepare_database_file():
    DATA_DIR.mkdir(
        mode=0o700,
        parents=True,
        exist_ok=True,
    )

    info = DATA_DIR.lstat()

    # made by the installer or another module with the default mode (755): our own
    # folder is closed to other users here; a link or someone else's folder is refused
    if (
        stat.S_ISDIR(info.st_mode)
        and info.st_uid == os.getuid()
        and stat.S_IMODE(info.st_mode) != 0o700
    ):
        DATA_DIR.chmod(0o700)
        info = DATA_DIR.lstat()

    if (
        not stat.S_ISDIR(info.st_mode)
        or info.st_uid != os.getuid()
        or stat.S_IMODE(info.st_mode) != 0o700
    ):
        raise RuntimeError("Unsafe data directory")

    try:
        fd = os.open(
            DB_PATH,
            os.O_CREAT
            | os.O_EXCL
            | os.O_WRONLY
            | os.O_NOFOLLOW,
            0o600,
        )
        os.close(fd)
    except FileExistsError:
        pass

    info = DB_PATH.lstat()

    if (
        not stat.S_ISREG(info.st_mode)
        or info.st_uid != os.getuid()
        or stat.S_IMODE(info.st_mode) != 0o600
    ):
        raise RuntimeError("Unsafe database file")

    for suffix in ("-wal", "-shm"):
        path = Path(str(DB_PATH) + suffix)

        if path.exists() or path.is_symlink():
            info = path.lstat()

            if (
                not stat.S_ISREG(info.st_mode)
                or info.st_uid != os.getuid()
                or stat.S_IMODE(info.st_mode) != 0o600
            ):
                raise RuntimeError(
                    "Unsafe database auxiliary file"
                )


@asynccontextmanager
async def database():
    prepare_database_file()

    async with aiosqlite.connect(
        DB_PATH,
        timeout=5,
    ) as db:
        db.row_factory = aiosqlite.Row

        await db.execute("PRAGMA foreign_keys = ON")
        await db.execute("PRAGMA busy_timeout = 5000")
        await db.execute("PRAGMA synchronous = FULL")

        try:
            yield db
        except BaseException:
            await db.rollback()
            raise


async def initialize_database():
    async with database() as db:
        async with db.execute(
            "PRAGMA user_version"
        ) as cursor:
            version = (await cursor.fetchone())[0]

        if version > SCHEMA_VERSION:
            raise RuntimeError(
                "Unsupported database schema version"
            )

        async with db.execute(
            "PRAGMA journal_mode = WAL"
        ) as cursor:
            mode = (await cursor.fetchone())[0]

        if mode.lower() != "wal":
            raise RuntimeError("Unable to enable WAL")

        if version == 0:
            await db.executescript(
                "BEGIN IMMEDIATE;\n"
                + SCHEMA
                + f"\nPRAGMA user_version = {SCHEMA_VERSION};\nCOMMIT;"
            )
            version = SCHEMA_VERSION

        for target, statements in MIGRATIONS:
            if version < target:
                await db.executescript(
                    "BEGIN IMMEDIATE;\n"
                    + statements
                    + f"\nPRAGMA user_version = {target};\nCOMMIT;"
                )
                version = target

        await db.execute(
            """
            UPDATE messages
            SET status = 'interrupted',
                updated_at = strftime(
                    '%Y-%m-%dT%H:%M:%fZ', 'now'
                )
            WHERE status = 'streaming'
            """
        )

        await db.commit()
