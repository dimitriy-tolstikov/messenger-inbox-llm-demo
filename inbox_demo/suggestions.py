from __future__ import annotations

import logging
from datetime import datetime, timezone

from .conversations import (
    get_conversation,
    latest_message_id,
    latest_suggestion,
    list_messages,
    save_suggestion,
)
from .llm import build_provider, format_transcript
from .logging_config import log_event

log = logging.getLogger("inbox_demo.suggestions")


def _parse_sqlite_ts(value: str) -> datetime:
    """SQLite datetime('now') → naive UTC; допускаем ISO с Z."""
    raw = (value or "").strip().replace("Z", "+00:00")
    dt = datetime.fromisoformat(raw)
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def _suggestion_payload(conv: dict, suggestion_id: int, text: str, provider: str, *, cached: bool) -> dict:
    return {
        "conversation_id": conv["id"],
        "suggestion_id": suggestion_id,
        "channel": conv["channel"],
        "customer_id": conv["customer_id"],
        "pipeline_stage": conv["pipeline_stage"],
        "suggestion": text,
        "provider": provider,
        "cached": cached,
    }


def _cache_is_fresh(cached: dict, conversation_id: int, max_age_sec: int) -> bool:
    age = (datetime.now(timezone.utc) - _parse_sqlite_ts(str(cached["created_at"]))).total_seconds()
    if age > max(0, max_age_sec):
        return False
    last_id = latest_message_id(conversation_id)
    anchor = cached.get("anchor_message_id")
    if last_id is None:
        return True
    if anchor is None:
        # Старые записи без anchor: не рискуем отдать устаревшее.
        return False
    return int(last_id) == int(anchor)


def suggest_for_conversation(conversation_id: int, owner_id: str | None = None) -> dict:
    conv = get_conversation(conversation_id, owner_id=owner_id)
    if conv is None:
        raise LookupError("conversation_not_found")
    messages = list_messages(conversation_id, owner_id=owner_id)
    if not messages:
        raise ValueError("no_messages")
    provider = build_provider()
    transcript = format_transcript(messages)
    try:
        result = provider.suggest(
            transcript,
            pipeline_stage=str(conv.get("pipeline_stage") or "new"),
        )
    except Exception as exc:
        log_event(
            log, "suggestion_generated", level=logging.WARNING,
            conversation_id=conversation_id, channel=str(conv.get("channel") or ""),
            transcript_len=len(transcript), success=False, error_type=type(exc).__name__,
        )
        raise
    sid = save_suggestion(
        conversation_id, None, result.text, result.provider,
        owner_id=str(conv.get("owner_id") or "") or None,
    )
    # Только метаданные: без текста сообщения/подсказки (provider несёт модель, напр. openai:gpt-4o-mini).
    log_event(
        log, "suggestion_generated", conversation_id=conversation_id,
        channel=str(conv.get("channel") or ""), provider=result.provider,
        transcript_len=len(transcript), suggestion_len=len(result.text),
        cached=False, success=True,
    )
    return _suggestion_payload(conv, sid, result.text, result.provider, cached=False)


def suggest_for_conversation_cached(
    conversation_id: int, max_age_sec: int = 120, owner_id: str | None = None
) -> dict:
    """Повторный запрос оператора: отдать свежую подсказку без лишнего LLM-вызова."""
    conv = get_conversation(conversation_id, owner_id=owner_id)
    if conv is None:
        raise LookupError("conversation_not_found")
    cached = latest_suggestion(conversation_id, owner_id=owner_id)
    if cached and _cache_is_fresh(cached, conversation_id, max_age_sec):
        log_event(
            log, "suggestion_generated", conversation_id=conversation_id,
            channel=str(conv.get("channel") or ""), provider=str(cached["provider"]),
            suggestion_len=len(str(cached["text"])), cached=True, success=True,
        )
        return _suggestion_payload(
            conv,
            int(cached["id"]),
            str(cached["text"]),
            str(cached["provider"]),
            cached=True,
        )
    return suggest_for_conversation(conversation_id, owner_id=owner_id)
