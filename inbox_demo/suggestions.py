from __future__ import annotations

from .conversations import (
    get_conversation,
    latest_suggestion,
    list_messages,
    save_suggestion,
)
from .llm import build_provider, format_transcript


def suggest_for_conversation(conversation_id: int) -> dict:
    conv = get_conversation(conversation_id)
    if conv is None:
        raise LookupError("conversation_not_found")
    messages = list_messages(conversation_id)
    if not messages:
        raise ValueError("no_messages")
    provider = build_provider()
    result = provider.suggest(
        format_transcript(messages),
        pipeline_stage=str(conv.get("pipeline_stage") or "new"),
    )
    sid = save_suggestion(conversation_id, None, result.text, result.provider)
    return {
        "conversation_id": conversation_id,
        "suggestion_id": sid,
        "channel": conv["channel"],
        "customer_id": conv["customer_id"],
        "pipeline_stage": conv["pipeline_stage"],
        "suggestion": result.text,
        "provider": result.provider,
        "cached": False,
    }


def suggest_for_conversation_cached(conversation_id: int, max_age_sec: int = 120) -> dict:
    """Повторный запрос оператора: отдать свежую подсказку без лишнего LLM-вызова."""
    cached = latest_suggestion(conversation_id)
    if cached:
        return {
            "conversation_id": conversation_id,
            "suggestion_id": cached["id"],
            "suggestion": cached["text"],
            "provider": cached["provider"],
            "cached": True,
        }
    return suggest_for_conversation(conversation_id)