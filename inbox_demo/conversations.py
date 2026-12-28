from __future__ import annotations

import sqlite3

from .db import session
from .message_queue import enqueue_message

PIPELINE_STAGES = ("new", "qualified", "offer", "won", "lost")


def _belongs_to_owner(c: sqlite3.Connection, conversation_id: int, owner_id: str | None) -> bool:
    """owner_id=None — оператор/воркер: доступ ко всем тенантам."""
    if owner_id is None:
        return True
    row = c.execute(
        "SELECT 1 FROM conversations WHERE id = ? AND owner_id = ?",
        (conversation_id, owner_id),
    ).fetchone()
    return row is not None


def get_or_create_conversation(
    channel: str,
    customer_id: str,
    conn: sqlite3.Connection | None = None,
    owner_id: str = "demo",
) -> int:
    channel = channel.strip().lower()
    customer_id = customer_id.strip()
    with session(conn) as c:
        row = c.execute(
            "SELECT id FROM conversations WHERE owner_id = ? AND channel = ? AND customer_id = ?",
            (owner_id, channel, customer_id),
        ).fetchone()
        if row:
            return int(row["id"])
        cur = c.execute(
            "INSERT INTO conversations (owner_id, channel, customer_id) VALUES (?, ?, ?)",
            (owner_id, channel, customer_id),
        )
        return int(cur.lastrowid)


def ingest_inbound(
    channel: str,
    customer_id: str,
    text: str,
    external_id: str | None = None,
    conn: sqlite3.Connection | None = None,
    owner_id: str = "demo",
) -> dict:
    """Идемпотентный приём: повтор external_id не создаёт дубль сообщения."""
    text = text.strip()
    if not text:
        raise ValueError("empty message")
    external_id = (external_id or "").strip() or None
    with session(conn) as c:
        conv_id = get_or_create_conversation(channel, customer_id, c, owner_id=owner_id)
        if external_id:
            dup = c.execute(
                """
                SELECT id FROM messages
                WHERE conversation_id = ? AND external_id = ?
                """,
                (conv_id, external_id),
            ).fetchone()
            if dup:
                q = c.execute(
                    """
                    SELECT * FROM message_queue
                    WHERE message_id = ? ORDER BY id DESC LIMIT 1
                    """,
                    (dup["id"],),
                ).fetchone()
                return {
                    "conversation_id": conv_id,
                    "message_id": int(dup["id"]),
                    "queue_id": int(q["id"]) if q else None,
                    "duplicate": True,
                }
        cur = c.execute(
            """
            INSERT INTO messages (conversation_id, direction, external_id, text)
            VALUES (?, 'inbound', ?, ?)
            """,
            (conv_id, external_id, text),
        )
        msg_id = int(cur.lastrowid)
        c.execute(
            "UPDATE conversations SET updated_at = datetime('now') WHERE id = ?",
            (conv_id,),
        )
        qrow = enqueue_message(conv_id, msg_id, c)
        return {
            "conversation_id": conv_id,
            "message_id": msg_id,
            "queue_id": qrow["id"],
            "duplicate": False,
        }


def add_outbound(
    conversation_id: int,
    text: str,
    conn: sqlite3.Connection | None = None,
    owner_id: str | None = None,
) -> int | None:
    text = text.strip()
    with session(conn) as c:
        if not _belongs_to_owner(c, conversation_id, owner_id):
            return None
        cur = c.execute(
            """
            INSERT INTO messages (conversation_id, direction, text)
            VALUES (?, 'outbound', ?)
            """,
            (conversation_id, text),
        )
        c.execute(
            "UPDATE conversations SET updated_at = datetime('now') WHERE id = ?",
            (conversation_id,),
        )
        return int(cur.lastrowid)


def list_messages(
    conversation_id: int,
    limit: int = 50,
    conn: sqlite3.Connection | None = None,
    owner_id: str | None = None,
) -> list[dict]:
    limit = max(1, min(limit, 200))
    with session(conn) as c:
        if not _belongs_to_owner(c, conversation_id, owner_id):
            return []
        rows = c.execute(
            """
            SELECT id, conversation_id, direction, text, external_id, created_at
            FROM messages
            WHERE conversation_id = ?
            ORDER BY id DESC
            LIMIT ?
            """,
            (conversation_id, limit),
        ).fetchall()
        return [dict(r) for r in reversed(rows)]


def get_conversation(
    conversation_id: int,
    conn: sqlite3.Connection | None = None,
    owner_id: str | None = None,
) -> dict | None:
    with session(conn) as c:
        if owner_id is None:
            row = c.execute(
                """
                SELECT id, owner_id, channel, customer_id, pipeline_stage, status,
                       created_at, updated_at
                FROM conversations WHERE id = ?
                """,
                (conversation_id,),
            ).fetchone()
        else:
            row = c.execute(
                """
                SELECT id, owner_id, channel, customer_id, pipeline_stage, status,
                       created_at, updated_at
                FROM conversations WHERE id = ? AND owner_id = ?
                """,
                (conversation_id, owner_id),
            ).fetchone()
        return dict(row) if row else None


def list_conversations(
    limit: int = 50,
    offset: int = 0,
    conn: sqlite3.Connection | None = None,
    owner_id: str | None = None,
) -> dict:
    limit = max(1, min(limit, 200))
    offset = max(0, offset)
    where, params = ("WHERE c.owner_id = ?", [owner_id]) if owner_id is not None else ("", [])
    with session(conn) as c:
        total = c.execute(
            f"SELECT COUNT(*) FROM conversations c {where}", params
        ).fetchone()[0]
        rows = c.execute(
            f"""
            SELECT c.*,
                   (SELECT text FROM messages m
                    WHERE m.conversation_id = c.id
                    ORDER BY m.id DESC LIMIT 1) AS last_message
            FROM conversations c
            {where}
            ORDER BY c.updated_at DESC
            LIMIT ? OFFSET ?
            """,
            (*params, limit, offset),
        ).fetchall()
        return {"items": [dict(r) for r in rows], "total": int(total), "limit": limit, "offset": offset}


def set_pipeline_stage(
    conversation_id: int,
    stage: str,
    conn: sqlite3.Connection | None = None,
    owner_id: str | None = None,
) -> dict | None:
    if stage not in PIPELINE_STAGES:
        raise ValueError("invalid pipeline_stage")
    with session(conn) as c:
        if owner_id is None:
            c.execute(
                """
                UPDATE conversations
                SET pipeline_stage = ?, updated_at = datetime('now')
                WHERE id = ?
                """,
                (stage, conversation_id),
            )
        else:
            c.execute(
                """
                UPDATE conversations
                SET pipeline_stage = ?, updated_at = datetime('now')
                WHERE id = ? AND owner_id = ?
                """,
                (stage, conversation_id, owner_id),
            )
        return get_conversation(conversation_id, c, owner_id=owner_id)


def latest_message_id(
    conversation_id: int,
    conn: sqlite3.Connection | None = None,
    owner_id: str | None = None,
) -> int | None:
    with session(conn) as c:
        if not _belongs_to_owner(c, conversation_id, owner_id):
            return None
        row = c.execute(
            """
            SELECT id FROM messages
            WHERE conversation_id = ?
            ORDER BY id DESC LIMIT 1
            """,
            (conversation_id,),
        ).fetchone()
        return int(row["id"]) if row else None


def save_suggestion(
    conversation_id: int,
    queue_id: int | None,
    text: str,
    provider: str,
    conn: sqlite3.Connection | None = None,
    owner_id: str | None = None,
) -> int | None:
    with session(conn) as c:
        if not _belongs_to_owner(c, conversation_id, owner_id):
            return None
        anchor = c.execute(
            """
            SELECT id FROM messages
            WHERE conversation_id = ?
            ORDER BY id DESC LIMIT 1
            """,
            (conversation_id,),
        ).fetchone()
        anchor_id = int(anchor["id"]) if anchor else None
        cur = c.execute(
            """
            INSERT INTO suggestions
                (queue_id, conversation_id, text, provider, anchor_message_id)
            VALUES (?, ?, ?, ?, ?)
            """,
            (queue_id, conversation_id, text, provider, anchor_id),
        )
        return int(cur.lastrowid)


def latest_suggestion(
    conversation_id: int,
    conn: sqlite3.Connection | None = None,
    owner_id: str | None = None,
) -> dict | None:
    with session(conn) as c:
        if not _belongs_to_owner(c, conversation_id, owner_id):
            return None
        row = c.execute(
            """
            SELECT * FROM suggestions
            WHERE conversation_id = ?
            ORDER BY id DESC LIMIT 1
            """,
            (conversation_id,),
        ).fetchone()
        return dict(row) if row else None

