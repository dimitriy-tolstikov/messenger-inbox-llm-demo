"""Агрегаты для оценки влияния ИИ-подсказок (демо-уровень)."""
from __future__ import annotations

from .db import session


def collect_metrics(conn=None, owner_id: str | None = None) -> dict:
    # owner_id=None — глобальная сводка (оператор); задан — только этот тенант.
    # (/health в api.py намеренно глобальный, /api/metrics — scoped.)
    conv_join = "JOIN conversations cv ON cv.id = "  # префикс для таблиц с conversation_id
    own = "WHERE cv.owner_id = ?" if owner_id is not None else ""
    own_params: tuple = () if owner_id is None else (owner_id,)
    with session(conn) as c:
        conversations = int(c.execute(
            "SELECT COUNT(*) FROM conversations" + (" WHERE owner_id = ?" if owner_id else ""),
            own_params,
        ).fetchone()[0])
        messages = int(c.execute(
            f"SELECT COUNT(*) FROM messages m {conv_join}m.conversation_id {own}", own_params,
        ).fetchone()[0])
        suggestions = int(c.execute(
            f"SELECT COUNT(*) FROM suggestions s {conv_join}s.conversation_id {own}", own_params,
        ).fetchone()[0])
        with_suggestion = int(
            c.execute(
                f"""
                SELECT COUNT(DISTINCT s.conversation_id) FROM suggestions s
                {conv_join}s.conversation_id {own}
                """,
                own_params,
            ).fetchone()[0]
        )
        queue_rows = c.execute(
            f"SELECT q.status, COUNT(*) AS n FROM message_queue q"
            f" {conv_join}q.conversation_id {own} GROUP BY q.status",
            own_params,
        ).fetchall()
        queue = {str(status): int(n) for status, n in queue_rows}
        stages = c.execute(
            """
            SELECT pipeline_stage, COUNT(*) AS n
            FROM conversations
            """ + (" WHERE owner_id = ?" if owner_id is not None else "") + """
            GROUP BY pipeline_stage
            """,
            own_params,
        ).fetchall()
        pipeline = {str(stage): int(n) for stage, n in stages}
        # Время до подсказки: от последнего inbound на момент генерации
        # (и worker с queue_id, и ручной suggest-reply).
        latency = c.execute(
            f"""
            SELECT
                AVG(
                    (julianday(s.created_at) - julianday((
                        SELECT m.created_at FROM messages m
                        WHERE m.conversation_id = s.conversation_id
                          AND m.direction = 'inbound'
                          AND m.created_at <= s.created_at
                        ORDER BY m.id DESC LIMIT 1
                    ))) * 86400.0
                ) AS avg_sec,
                MIN(
                    (julianday(s.created_at) - julianday((
                        SELECT m.created_at FROM messages m
                        WHERE m.conversation_id = s.conversation_id
                          AND m.direction = 'inbound'
                          AND m.created_at <= s.created_at
                        ORDER BY m.id DESC LIMIT 1
                    ))) * 86400.0
                ) AS min_sec,
                MAX(
                    (julianday(s.created_at) - julianday((
                        SELECT m.created_at FROM messages m
                        WHERE m.conversation_id = s.conversation_id
                          AND m.direction = 'inbound'
                          AND m.created_at <= s.created_at
                        ORDER BY m.id DESC LIMIT 1
                    ))) * 86400.0
                ) AS max_sec,
                COUNT(*) AS n
            FROM suggestions s
            {conv_join}s.conversation_id
            WHERE EXISTS (
                SELECT 1 FROM messages m
                WHERE m.conversation_id = s.conversation_id
                  AND m.direction = 'inbound'
                  AND m.created_at <= s.created_at
            )
            """
            + (" AND cv.owner_id = ?" if owner_id is not None else ""),
            own_params,
        ).fetchone()
        coverage = (with_suggestion / conversations) if conversations else 0.0
        return {
            "conversations": conversations,
            "messages": messages,
            "suggestions_total": suggestions,
            "conversations_with_suggestion": with_suggestion,
            "suggestion_coverage": round(coverage, 4),
            "queue": {
                "pending": queue.get("pending", 0),
                "processing": queue.get("processing", 0),
                "done": queue.get("done", 0),
                "skipped": queue.get("skipped", 0),
                "failed": queue.get("failed", 0),
            },
            "pipeline": pipeline,
            "suggestion_latency_sec": {
                "samples": int(latency["n"] or 0),
                "avg": round(float(latency["avg_sec"]), 3) if latency["avg_sec"] is not None else None,
                "min": round(float(latency["min_sec"]), 3) if latency["min_sec"] is not None else None,
                "max": round(float(latency["max_sec"]), 3) if latency["max_sec"] is not None else None,
            },
        }
