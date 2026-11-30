from __future__ import annotations

import os
from pathlib import Path


def hook_token() -> str:
    return os.environ.get("HOOK_TOKEN", "dev-secret-change-me").strip()


def db_path() -> Path:
    raw = os.environ.get("DEMO_DB_PATH", "").strip()
    if raw:
        return Path(raw)
    return Path(__file__).resolve().parent.parent / "data" / "inbox.db"


def llm_config() -> dict[str, str]:
    return {
        "base_url": os.environ.get("LLM_BASE_URL", "https://api.openai.com/v1").strip(),
        "api_key": os.environ.get("LLM_API_KEY", "").strip(),
        "model": os.environ.get("LLM_MODEL", "gpt-4o-mini").strip(),
        "rpm": os.environ.get("LLM_REQUESTS_PER_MINUTE", "30").strip(),
    }