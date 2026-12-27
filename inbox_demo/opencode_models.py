"""Каталог моделей opencode: `opencode-cli models` без кэша в БД.

Адаптация opencode_models из старшего Assistent: там каталог тянется с API
живого сервера и фильтруется префильтром; здесь демо — один CLI-вызов
с коротким TTL в памяти процесса.
"""
from __future__ import annotations

import logging
import subprocess
import time

from .config import opencode_bin

log = logging.getLogger("inbox_demo.opencode_models")

_cache: tuple[float, list[str]] = (0.0, [])
_TTL_SEC = 120.0


def list_models(refresh: bool = False) -> list[str]:
    global _cache
    now = time.monotonic()
    ts, cached = _cache
    if cached and not refresh and now - ts < _TTL_SEC:
        return cached
    try:
        r = subprocess.run(
            [opencode_bin(), "models"], capture_output=True, text=True, timeout=30
        )
        ids = [ln.strip() for ln in r.stdout.splitlines() if "/" in ln.strip()]
    except Exception as exc:  # noqa: BLE001
        log.warning("opencode models failed: %s", exc)
        ids = cached
    if ids:
        _cache = (now, ids)
    return ids


def first_model() -> str:
    ids = list_models()
    for mid in ids:
        if "flash" in mid.lower():
            return mid
    return ids[0] if ids else ""
