from __future__ import annotations

import sqlite3

from .db import session


def get_or_create_conversation(channel: str, customer_id: str, conn: sqlite3.Connection | None = None) -> int:
    channel = channel.strip().lower()
    customer_id = customer_id.strip()
    with session(conn) as c:
        row = c.execute(
            "SELECT id FROM conversations WHERE channel = ? AND customer_id = ?",
            (channel, customer_id),
        ).fetchone()
        if row:
            return int(row["id"])
        cur = c.execute(
            "INSERT INTO conversations (channel, customer_id) VALUES (?, ?)",
            (channel, customer_id),
        )
        return int(cur.lastrowid)


def add_message(
    conversation_id: int,
    direction: str,
    text: str,
    conn: sqlite3.Connection | None = None,
) -> int:
    text = text.strip()
    if not text:
        raise ValueError("empty message")
    if direction not in ("inbound", "outbound"):
        raise ValueError("invalid direction")
    with session(conn) as c:
        cur = c.execute(
            """
            INSERT INTO messages (conversation_id, direction, text)
            VALUES (?, ?, ?)
            """,
            (conversation_id, direction, text),
        )
        c.execute(
            "UPDATE conversations SET updated_at = datetime('now') WHERE id = ?",
            (conversation_id,),
        )
        return int(cur.lastrowid)


def list_messages(conversation_id: int, limit: int = 50, conn: sqlite3.Connection | None = None) -> list[dict]:
    limit = max(1, min(limit, 200))
    with session(conn) as c:
        rows = c.execute(
            """
            SELECT id, conversation_id, direction, text, created_at
            FROM messages
            WHERE conversation_id = ?
            ORDER BY id DESC
            LIMIT ?
            """,
            (conversation_id, limit),
        ).fetchall()
        items = [dict(r) for r in reversed(rows)]
        return items


def get_conversation(conversation_id: int, conn: sqlite3.Connection | None = None) -> dict | None:
    with session(conn) as c:
        row = c.execute(
            "SELECT id, channel, customer_id, status, created_at, updated_at FROM conversations WHERE id = ?",
            (conversation_id,),
        ).fetchone()
        return dict(row) if row else None