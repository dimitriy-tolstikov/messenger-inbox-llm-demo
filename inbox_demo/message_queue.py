"""Очередь входящих сообщений (event-driven pattern)."""
from __future__ import annotations

import sqlite3

from .db import session

QUEUE_STATUSES = ("pending", "processing", "done", "skipped", "failed")
_STALE_PROCESSING_MINUTES = 15
_ORDER_SQL = "ORDER BY id ASC"


def _row(row: sqlite3.Row) -> dict:
    return dict(row)


def requeue_stale_processing(conn: sqlite3.Connection | None = None) -> int:
    """processing → pending, если обработчик упал до завершения."""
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


def _owner_join(owner_id: str | None) -> tuple[str, list[object]]:
    """Фильтр тенанта через JOIN conversations; owner_id=None — все тенанты."""
    if owner_id is None:
        return "", []
    return "JOIN conversations ocv ON ocv.id = q.conversation_id AND ocv.owner_id = ?", [owner_id]


def count_pending(
    conn: sqlite3.Connection | None = None, *, requeue: bool = True, owner_id: str | None = None
) -> int:
    join, params = _owner_join(owner_id)
    with session(conn) as c:
        if requeue:
            requeue_stale_processing(c)
        row = c.execute(
            f"SELECT COUNT(*) AS n FROM message_queue q {join} WHERE q.status = 'pending'",
            params,
        ).fetchone()
        return int(row["n"] if row else 0)


def status_counts(
    conn: sqlite3.Connection | None = None, *, requeue: bool = True, owner_id: str | None = None
) -> dict[str, int]:
    join, params = _owner_join(owner_id)
    counts = {s: 0 for s in QUEUE_STATUSES}
    with session(conn) as c:
        if requeue:
            requeue_stale_processing(c)
        for status, n in c.execute(
            f"SELECT q.status, COUNT(*) FROM message_queue q {join} GROUP BY q.status",
            params,
        ).fetchall():
            counts[str(status)] = int(n)
    return counts


def enqueue_message(
    conversation_id: int,
    message_id: int,
    conn: sqlite3.Connection | None = None,
) -> dict:
    with session(conn) as c:
        requeue_stale_processing(c)
        existing = c.execute(
            """
            SELECT * FROM message_queue
            WHERE conversation_id = ? AND message_id = ?
            """,
            (conversation_id, message_id),
        ).fetchone()
        if existing:
            return _row(existing)
        cur = c.execute(
            """
            INSERT INTO message_queue (conversation_id, message_id, status)
            VALUES (?, ?, 'pending')
            """,
            (conversation_id, message_id),
        )
        row = c.execute(
            "SELECT * FROM message_queue WHERE id = ?", (cur.lastrowid,)
        ).fetchone()
        return _row(row)


def claim_queue(limit: int = 20, conn: sqlite3.Connection | None = None) -> list[dict]:
    """Забрать pending одним UPDATE … RETURNING."""
    limit = max(1, min(limit, 50))
    with session(conn) as c:
        requeue_stale_processing(c)
        rows = c.execute(
            f"""
            UPDATE message_queue
            SET status = 'processing', updated_at = datetime('now')
            WHERE id IN (
                SELECT id FROM message_queue
                WHERE status = 'pending'
                {_ORDER_SQL}
                LIMIT ?
            )
            RETURNING *
            """,
            (limit,),
        ).fetchall()
        if not rows:
            return []
        ids = [r["id"] for r in rows]
        detail = c.execute(
            f"""
            SELECT q.id AS queue_id, q.status, q.note, q.created_at AS queue_created_at,
                   m.id AS message_id, m.text AS message_text, m.direction, m.external_id,
                   cv.id AS conversation_id, cv.owner_id AS owner_id, cv.channel, cv.customer_id, cv.pipeline_stage
            FROM message_queue q
            JOIN messages m ON m.id = q.message_id
            JOIN conversations cv ON cv.id = q.conversation_id
            WHERE q.id IN ({",".join("?" * len(ids))})
            ORDER BY q.id
            """,
            ids,
        ).fetchall()
        return [_row(r) for r in detail]


def set_queue_status(
    queue_id: int,
    status: str,
    note: str = "",
    conn: sqlite3.Connection | None = None,
    owner_id: str | None = None,
) -> dict | None:
    if status not in QUEUE_STATUSES:
        raise ValueError(f"invalid status: {status}")
    with session(conn) as c:
        if owner_id is not None:
            owned = c.execute(
                "SELECT 1 FROM message_queue q JOIN conversations cv ON cv.id = q.conversation_id"
                " WHERE q.id = ? AND cv.owner_id = ?",
                (queue_id, owner_id),
            ).fetchone()
            if owned is None:
                return None
        c.execute(
            """
            UPDATE message_queue
            SET status = ?, note = ?, updated_at = datetime('now')
            WHERE id = ?
            """,
            (status, note[:500], queue_id),
        )
        row = c.execute("SELECT * FROM message_queue WHERE id = ?", (queue_id,)).fetchone()
        return _row(row) if row else None


def list_page(
    *,
    status: str | None = None,
    limit: int = 50,
    offset: int = 0,
    conn: sqlite3.Connection | None = None,
    owner_id: str | None = None,
) -> dict:
    if status is not None and status not in QUEUE_STATUSES:
        raise ValueError("invalid_status")
    limit = max(1, min(limit, 200))
    offset = max(0, offset)
    with session(conn) as c:
        requeue_stale_processing(c)
        conds: list[str] = []
        params: list[object] = []
        if status:
            conds.append("q.status = ?")
            params.append(status)
        if owner_id is not None:
            conds.append("cv.owner_id = ?")
            params.append(owner_id)
        where = f"WHERE {' AND '.join(conds)}" if conds else ""
        total = c.execute(
            f"SELECT COUNT(*) FROM message_queue q"
            f" JOIN conversations cv ON cv.id = q.conversation_id {where}",
            params,
        ).fetchone()[0]
        rows = c.execute(
            f"""
            SELECT q.*, m.text AS message_text, cv.channel, cv.customer_id, cv.owner_id AS owner_id
            FROM message_queue q
            JOIN messages m ON m.id = q.message_id
            JOIN conversations cv ON cv.id = q.conversation_id
            {where}
            ORDER BY q.id DESC
            LIMIT ? OFFSET ?
            """,
            (*params, limit, offset),
        ).fetchall()
        return {
            "items": [_row(r) for r in rows],
            "total": int(total),
            "limit": limit,
            "offset": offset,
            "status": status,
        }