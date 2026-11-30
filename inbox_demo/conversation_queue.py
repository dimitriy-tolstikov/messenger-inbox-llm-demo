"""Очередь входящих сообщений (упрощённый паттерн production vacancy_queue)."""
from __future__ import annotations

import sqlite3

from .db import session

QUEUE_STATUSES = ("pending", "processing", "done", "skipped", "failed")
_STALE_PROCESSING_MINUTES = 15


def _row(row: sqlite3.Row) -> dict:
    return dict(row)


def requeue_stale_processing(conn: sqlite3.Connection | None = None) -> int:
    with session(conn) as c:
        cur = c.execute(
            """
            UPDATE message_queue SET status = 'pending', updated_at = datetime('now')
            WHERE status = 'processing'
              AND updated_at < datetime('now', ?)
            """,
            (f"-{_STALE_PROCESSING_MINUTES} minutes",),
        )
        return cur.rowcount


def count_pending(conn: sqlite3.Connection | None = None) -> int:
    with session(conn) as c:
        row = c.execute(
            "SELECT COUNT(*) AS n FROM message_queue WHERE status = 'pending'"
        ).fetchone()
        return int(row["n"] if row else 0)


def enqueue_message(conversation_id: int, message_id: int, conn: sqlite3.Connection | None = None) -> int:
    with session(conn) as c:
        cur = c.execute(
            """
            INSERT INTO message_queue (conversation_id, message_id, status)
            VALUES (?, ?, 'pending')
            """,
            (conversation_id, message_id),
        )
        return int(cur.lastrowid)


def claim_pending(limit: int = 20, conn: sqlite3.Connection | None = None) -> list[dict]:
    requeue_stale_processing(conn)
    limit = max(1, min(limit, 50))
    with session(conn) as c:
        rows = c.execute(
            """
            SELECT q.id, q.conversation_id, q.message_id, q.status, q.note,
                   q.created_at, q.updated_at,
                   m.text AS message_text, m.direction,
                   cv.channel, cv.customer_id
            FROM message_queue q
            JOIN messages m ON m.id = q.message_id
            JOIN conversations cv ON cv.id = q.conversation_id
            WHERE q.status = 'pending'
            ORDER BY q.id ASC
            LIMIT ?
            """,
            (limit,),
        ).fetchall()
        if not rows:
            return []
        ids = [r["id"] for r in rows]
        placeholders = ",".join("?" * len(ids))
        c.execute(
            f"""
            UPDATE message_queue SET status = 'processing', updated_at = datetime('now')
            WHERE id IN ({placeholders}) AND status = 'pending'
            """,
            ids,
        )
        return [_row(r) for r in rows]


def set_queue_status(
    queue_id: int,
    status: str,
    note: str = "",
    conn: sqlite3.Connection | None = None,
) -> bool:
    if status not in QUEUE_STATUSES:
        raise ValueError(f"invalid status: {status}")
    with session(conn) as c:
        cur = c.execute(
            """
            UPDATE message_queue
            SET status = ?, note = ?, updated_at = datetime('now')
            WHERE id = ?
            """,
            (status, note[:500], queue_id),
        )
        return cur.rowcount > 0