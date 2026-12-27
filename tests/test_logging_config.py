"""JSON-formatter: поля ts/level/logger/event + extra, без текста сообщений."""
from __future__ import annotations

import json
import logging

from inbox_demo.logging_config import JsonFormatter, log_event


class _Capture(logging.Handler):
    def __init__(self) -> None:
        super().__init__(level=logging.DEBUG)
        self.records: list[logging.LogRecord] = []

    def emit(self, record: logging.LogRecord) -> None:
        self.records.append(record)


def test_json_formatter_includes_core_and_extra_fields() -> None:
    logger = logging.getLogger("inbox_demo.test_logging")
    handler = _Capture()
    logger.handlers = [handler]
    logger.propagate = False
    logger.setLevel(logging.DEBUG)
    try:
        log_event(logger, "suggestion_generated", channel="vk", suggestion_len=42, success=True)
    finally:
        logger.handlers = []
    assert len(handler.records) == 1

    payload = json.loads(JsonFormatter().format(handler.records[0]))
    assert payload["level"] == "INFO"
    assert payload["logger"] == "inbox_demo.test_logging"
    assert payload["event"] == "suggestion_generated"
    assert payload["channel"] == "vk"
    assert payload["suggestion_len"] == 42
    assert payload["success"] is True
    assert payload["ts"].endswith("+00:00")
    assert "text" not in payload
