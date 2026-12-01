"""Агрегаты для оценки влияния ИИ-подсказок (демо-уровень)."""
from __future__ import annotations

from .db import session


def collect_metrics(conn=None) -> dict:
    with session(conn) as c:
        conversations = int(c.execute("SELECT COUNT(*) FROM conversations").fetchone()[0])
        messages = int(c.execute("SELECT COUNT(*) FROM messages").fetchone()[0])
        suggestions = int(c.execute("SELECT COUNT(*) FROM suggestions").fetchone()[0])
        with_suggestion = int(
            c.execute(
                """
                SELECT COUNT(DISTINCT conversation_id) FROM suggestions
                """
            ).fetchone()[0]
        )
        queue_rows = c.execute(
            "SELECT status, COUNT(*) AS n FROM message_queue GROUP BY status"
        ).fetchall()
        queue = {str(status): int(n) for status, n in queue_rows}
        stages = c.execute(
            """
            SELECT pipeline_stage, COUNT(*) AS n
            FROM conversations
            GROUP BY pipeline_stage
            """
        ).fetchall()
        pipeline = {str(stage): int(n) for stage, n in stages}
        # Время до подсказки: от последнего inbound на момент генерации
        # (и worker с queue_id, и ручной suggest-reply).
        latency = c.execute(
            """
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
            WHERE EXISTS (
                SELECT 1 FROM messages m
                WHERE m.conversation_id = s.conversation_id
                  AND m.direction = 'inbound'
                  AND m.created_at <= s.created_at
            )
            """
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
