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


def ui_token() -> str:
    return os.environ.get("INBOX_UI_TOKEN", "dev-secret").strip()


def get_setting(key: str, default: str = "") -> str:
    """Настройка из control_settings (UI), иначе env, иначе default."""
    try:
        from .db import session

        with session() as c:
            row = c.execute(
                "SELECT value FROM control_settings WHERE key = ?", (key,)
            ).fetchone()
        if row is not None:
            return str(row["value"])
    except Exception:
        pass
    return os.environ.get(key, default).strip()


def set_setting(key: str, value: str) -> None:
    from .db import session

    with session() as c:
        c.execute(
            "INSERT INTO control_settings (key, value, updated_at) VALUES (?, ?, datetime('now'))"
            " ON CONFLICT(key) DO UPDATE SET value = excluded.value, updated_at = datetime('now')",
            (key, value),
        )
    os.environ[key] = value


def opencode_bin() -> str:
    # Только env деплоя: UI-настройки (control_settings) бинарь не задают.
    raw = os.environ.get("INBOX_OPENCODE_BIN", "").strip()
    if raw:
        return raw
    import shutil

    return shutil.which("opencode-cli") or "/usr/share/opencode/opencode-cli"


def llm_config() -> dict[str, str]:
    return {
        "base_url": os.environ.get("LLM_BASE_URL", "https://api.openai.com/v1").strip(),
        "api_key": os.environ.get("LLM_API_KEY", "").strip(),
        "model": os.environ.get("LLM_MODEL", "gpt-4o-mini").strip(),
        "rpm": os.environ.get("LLM_REQUESTS_PER_MINUTE", "30").strip(),
    }