"""Загрузка обезличенных демо-диалогов (интернет-магазин кастомных часов)."""
from __future__ import annotations

import argparse
import json
import logging
from pathlib import Path

from .conversations import (
    add_outbound,
    get_or_create_conversation,
    ingest_inbound,
    set_pipeline_stage,
)
from .db import init_db
from .logging_config import configure_logging, log_event

log = logging.getLogger("inbox_demo.seed")

DEFAULT_FIXTURE = Path(__file__).resolve().parent.parent / "fixtures" / "sample_dialogs.json"


def load_fixture(path: Path) -> list[dict]:
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, list):
        raise ValueError("fixture must be a JSON array")
    return data


def seed_dialogs(
    path: Path | None = None, *, enqueue: bool = True, owner_id: str | None = None
) -> dict:
    """Создаёт диалоги из фикстуры. Возвращает сводку.

    owner_id: тенант сида; по умолчанию env INBOX_SEED_OWNER или 'demo'.
    """
    import os

    owner_id = owner_id or os.environ.get("INBOX_SEED_OWNER", "").strip() or "demo"
    init_db()
    fixture_path = path or DEFAULT_FIXTURE
    dialogs = load_fixture(fixture_path)
    created = 0
    messages = 0
    for dialog in dialogs:
        channel = str(dialog["channel"])
        customer_id = str(dialog["customer_id"])
        conv_id = get_or_create_conversation(channel, customer_id, owner_id=owner_id)
        for msg in dialog.get("messages") or []:
            direction = str(msg.get("direction") or "inbound")
            text = str(msg.get("text") or "").strip()
            if not text:
                continue
            if direction == "outbound":
                add_outbound(conv_id, text)
                messages += 1
                continue
            if enqueue:
                ingest_inbound(
                    channel,
                    customer_id,
                    text,
                    external_id=msg.get("external_id"),
                    owner_id=owner_id,
                )
            else:
                # без очереди — только история (для ручных сценариев)
                from .db import session

                with session() as c:
                    c.execute(
                        """
                        INSERT INTO messages (conversation_id, direction, external_id, text)
                        VALUES (?, 'inbound', ?, ?)
                        """,
                        (conv_id, msg.get("external_id"), text),
                    )
            messages += 1
        stage = str(dialog.get("pipeline_stage") or "").strip()
        if stage:
            set_pipeline_stage(conv_id, stage)
        created += 1
    summary = {
        "fixture": str(fixture_path),
        "dialogs": created,
        "messages": messages,
        "enqueue": enqueue,
        "owner_id": owner_id,
    }
    log_event(log, "seed_completed", dialogs=created, messages=messages, enqueue=enqueue, owner_id=owner_id)
    return summary


def main() -> None:
    configure_logging()
    parser = argparse.ArgumentParser(description="Seed anonymized sample dialogs")
    parser.add_argument(
        "--fixture",
        type=Path,
        default=DEFAULT_FIXTURE,
        help="path to sample_dialogs.json",
    )
    parser.add_argument(
        "--no-enqueue",
        action="store_true",
        help="do not put inbound messages on the processing queue",
    )
    args = parser.parse_args()
    seed_dialogs(args.fixture, enqueue=not args.no_enqueue)  # seed_completed — в логгере


if __name__ == "__main__":
    main()
