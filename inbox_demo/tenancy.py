"""Изоляция тенантов по гостю портала (owner_id).

Корень тенанта — таблица conversations. Разрешение владельца запроса:
1. Заголовок X-Auth-User-Id (портал-SSO) → этот гость = owner. Если задан
   AUTH_SIGNING_SECRET, подпись сверяется как в CrmSystem (HMAC-SHA256 hex,
   legacy по user_id и новый формат с X-Auth-Timestamp ±300с); битая → 401.
   Без секрета заголовок принимается как есть (локальная разработка).
2. Валидный UI-токен оператора → owner=None (все тенанты).
3. Иначе → owner='demo' (легаси/локальный тенант).

owner=None — сентинел «оператор видит всех» во всех core-функциях.
"""
from __future__ import annotations

import hashlib
import hmac
import logging
import os
import time

from fastapi import Header, HTTPException

from .config import ui_token
from .logging_config import log_event
from .token_auth import token_matches

log = logging.getLogger("inbox_demo.tenancy")

DEMO_OWNER = "demo"
_SIGNATURE_TOLERANCE_SEC = 300


def verify_guest_signature(
    user_id: str,
    signature: str | None,
    timestamp: str | None = None,
    secret: str | None = None,
) -> bool:
    """Проверить подпись гостя портала (зеркало CrmSystem.guest_id).

    Секрет не задан → True (локальная разработка, заголовок как есть).
    """
    secret = os.environ.get("AUTH_SIGNING_SECRET", "") if secret is None else secret
    if not secret:
        return True
    sig = (signature or "").strip().lower()
    ts = (timestamp or "").strip()
    if ts:
        try:
            ts_int = int(ts)
        except ValueError:
            return False
        if abs(int(time.time()) - ts_int) > _SIGNATURE_TOLERANCE_SEC:
            return False
        expected = hmac.new(secret.encode(), f"{user_id}.{ts}".encode(), hashlib.sha256).hexdigest()
    else:
        expected = hmac.new(secret.encode(), user_id.encode(), hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected, sig)


def resolve_owner_raw(
    x_auth_user_id: str | None,
    x_auth_signature: str | None = None,
    x_auth_timestamp: str | None = None,
    provided_token: str = "",
) -> str | None:
    """Чистая логика разрешения: owner_id гостя / None (оператор) / 'demo'.

    Бросает HTTPException(401) при битой подписи гостя.
    provided_token — уже извлечённый Bearer/X-Assistent-Token.
    """
    uid = (x_auth_user_id or "").strip()
    if uid:
        if not verify_guest_signature(uid, x_auth_signature, x_auth_timestamp):
            log_event(log, "guest_signature_rejected", level=logging.WARNING)
            raise HTTPException(status_code=401, detail="unauthorized")
        return uid
    if token_matches(provided_token, ui_token()):
        return None
    return DEMO_OWNER


def provided_token(x_assistent_token: str | None, authorization: str | None) -> str:
    if authorization and authorization.lower().startswith("bearer "):
        return authorization[7:].strip()
    return (x_assistent_token or "").strip()


def ensure_tenant_seeded(owner: str | None) -> None:
    """Ленивый демо-сид нового гостя: нет диалогов → seed_dialogs(owner)."""
    if owner is None or owner == DEMO_OWNER:
        return
    from .db import session

    with session() as c:
        n = c.execute(
            "SELECT COUNT(*) FROM conversations WHERE owner_id = ?", (owner,)
        ).fetchone()[0]
    if int(n) > 0:
        return
    from .seed import seed_dialogs

    seed_dialogs(owner_id=owner)


def get_owner(
    x_assistent_token: str | None = Header(default=None),
    authorization: str | None = Header(default=None),
    x_auth_user_id: str | None = Header(default=None, alias="X-Auth-User-Id"),
    x_auth_signature: str | None = Header(default=None, alias="X-Auth-Signature"),
    x_auth_timestamp: str | None = Header(default=None, alias="X-Auth-Timestamp"),
) -> str | None:
    """FastAPI-dependency: разрешённый owner (None = оператор, все тенанты)."""
    owner = resolve_owner_raw(
        x_auth_user_id,
        x_auth_signature,
        x_auth_timestamp,
        provided_token(x_assistent_token, authorization),
    )
    # Гостю без диалогов подсеваем демо — каждый scoped-роут получает их бесплатно.
    # Оператор (None) и demo не сеются.
    try:
        ensure_tenant_seeded(owner)
    except Exception:  # noqa: BLE001 — сид не должен ломать чтение тенанта
        log.exception("lazy seed failed for tenant")
    return owner


def header_owner_or_none(x_auth_user_id: str | None) -> str | None:
    """Для операторских мутаций (chat/send): owner из заголовка, если он есть."""
    uid = (x_auth_user_id or "").strip()
    return uid or None
