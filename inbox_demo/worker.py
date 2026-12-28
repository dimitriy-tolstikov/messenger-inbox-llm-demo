"""Обработчик очереди: claim → LLM → suggestion → done."""
from __future__ import annotations

import argparse
import logging
import time

from .conversations import list_messages, save_suggestion, set_pipeline_stage
from .db import init_db
from .llm import build_provider, format_transcript
from .logging_config import configure_logging, log_event
from .message_queue import claim_queue, set_queue_status

log = logging.getLogger("inbox_demo.worker")


def _heartbeat_suggest() -> None:
    """Статус для Control UI (/api/status): pid + свежий heartbeat."""
    import os

    from .db import session

    with session() as c:
        c.execute(
            "INSERT INTO worker_state (name, pid, heartbeat_at, info)"
            " VALUES ('suggest-worker', ?, datetime('now'), 'queue worker')"
            " ON CONFLICT(name) DO UPDATE SET pid = excluded.pid,"
            " heartbeat_at = datetime('now'), info = excluded.info",
            (os.getpid(),),
        )


def process_batch(limit: int = 20) -> int:
    provider = build_provider()
    items = claim_queue(limit=limit)
    done = 0
    for item in items:
        qid = int(item["queue_id"])
        conv_id = int(item["conversation_id"])
        owner_id = str(item.get("owner_id") or "demo")
        try:
            messages = list_messages(conv_id, owner_id=owner_id)
            transcript = format_transcript(messages)
            stage = str(item.get("pipeline_stage") or "new")
            result = provider.suggest(transcript, pipeline_stage=stage)
            save_suggestion(conv_id, qid, result.text, result.provider, owner_id=owner_id)
            if stage == "new" and "?" in (item.get("message_text") or ""):
                set_pipeline_stage(conv_id, "qualified", owner_id=owner_id)
            set_queue_status(qid, "done", note=f"provider={result.provider}", owner_id=owner_id)
            log_event(
                log, "queue_item_done", queue_id=qid, conversation_id=conv_id,
                channel=str(item.get("channel") or ""), provider=result.provider,
                suggestion_len=len(result.text), transcript_len=len(transcript),
            )
            done += 1
        except Exception as exc:
            # Статуса dead в очереди нет (pending/processing/done/skipped/failed):
            # терминальный провал — failed, отдельного события dead не вводим.
            log_event(
                log, "queue_item_failed", level=logging.ERROR, queue_id=qid,
                conversation_id=conv_id, channel=str(item.get("channel") or ""),
                error_type=type(exc).__name__,
            )
            log.exception("queue %s failed", qid)
            set_queue_status(qid, "failed", note=str(exc)[:500], owner_id=owner_id)
    return done


def main() -> None:
    configure_logging()
    parser = argparse.ArgumentParser(description="Process message_queue batch")
    parser.add_argument("--once", action="store_true", help="single batch and exit")
    parser.add_argument("--interval", type=float, default=5.0, help="poll seconds in loop mode")
    parser.add_argument("--limit", type=int, default=20)
    args = parser.parse_args()
    init_db()
    if args.once:
        n = process_batch(args.limit)
        log.info("processed %s items", n)
        return
    while True:
        n = process_batch(args.limit)
        if n:
            log.info("processed %s items", n)
        _heartbeat_suggest()
        time.sleep(max(0.5, args.interval))


if __name__ == "__main__":
    main()