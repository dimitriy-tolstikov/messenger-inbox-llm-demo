"""Сравнение секретов без утечки по времени сравнения."""
from __future__ import annotations

import hmac


def token_matches(provided: str, expected: str) -> bool:
    if not provided or not expected:
        return False
    return hmac.compare_digest(provided.encode("utf-8"), expected.encode("utf-8"))