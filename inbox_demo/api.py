from __future__ import annotations

import logging
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import Depends, FastAPI, Header, HTTPException, Request
from fastapi.responses import FileResponse, HTMLResponse
from fastapi.staticfiles import StaticFiles
from starlette.middleware.gzip import GZipMiddleware
from pydantic import BaseModel, Field

from .config import hook_token
from .conversations import (
    get_conversation,
    ingest_inbound,
    list_conversations,
    list_messages,
    set_pipeline_stage,
)
from .db import init_db
from .logging_config import configure_logging, log_event
from .message_queue import claim_queue, count_pending, list_page, set_queue_status, status_counts
from .metrics import collect_metrics
from .suggestions import suggest_for_conversation_cached
from .tenancy import get_owner
from .token_auth import token_matches

configure_logging()

TOKEN_HEADER = "X-Hook-Token"
STATIC_DIR = Path(__file__).resolve().parent / "static"

log = logging.getLogger("inbox_demo.api")


def require_hook_token(x_hook_token: str | None = Header(default=None)) -> None:
    if not token_matches((x_hook_token or "").strip(), hook_token()):
        log_event(log, "webhook_rejected", level=logging.WARNING, reason="unauthorized")
        raise HTTPException(status_code=401, detail="unauthorized")


class InboundMessage(BaseModel):
    channel: str = Field(..., examples=["vk", "max", "telegram"])
    customer_id: str
    text: str
    external_id: str | None = None
    owner_id: str | None = None


class PipelinePatch(BaseModel):
    stage: str


class QueueStatusBody(BaseModel):
    status: str
    note: str = ""


@asynccontextmanager
async def lifespan(app: FastAPI):
    init_db()
    yield


app = FastAPI(
    title="Messenger Inbox & LLM Sales Assistant",
    version="0.3.0",
    description=(
        "Прототип единого инбокса мессенджеров и ИИ-подсказок ответов менеджеру. "
        "Не полноценная CRM: без реальных адаптеров VK/Max и без биллинга."
    ),
    lifespan=lifespan,
)

# Статика SPA (196K JS) раньше отдавалась без сжатия и кэша: каждый заход —
# повторная загрузка ассетов. GZipMiddleware + immutable-кэш для хешированных
# /assets/* (имя файла меняется при пересборке) убирают оба расхода.
app.add_middleware(GZipMiddleware, minimum_size=512)


@app.middleware("http")
async def _immutable_assets_cache(request: Request, call_next):
    response = await call_next(request)
    if request.url.path.startswith("/assets/"):
        response.headers["Cache-Control"] = "public, max-age=31536000, immutable"
    return response


@app.get("/health")
def health() -> dict:
    # Healthcheck каждые 15s не должен писать в БД (requeue = UPDATE + lock):
    # только чтение, воркер и так возвращает stale-processing в pending.
    # Счётчики намеренно глобальные (без тенанта): health — не пользовательский роут.
    return {"ok": True, "pending_queue": count_pending(requeue=False),
            "queue": status_counts(requeue=False)}


@app.get("/api/metrics")
def api_metrics(owner: str | None = Depends(get_owner)) -> dict:
    return collect_metrics(owner_id=owner)


@app.post("/hooks/inbound-message", dependencies=[Depends(require_hook_token)])
def inbound_message(body: InboundMessage) -> dict:
    import os

    owner = (body.owner_id or "").strip() or os.environ.get("INBOX_DEFAULT_OWNER", "").strip() or "demo"
    try:
        result = ingest_inbound(
            body.channel, body.customer_id, body.text, body.external_id, owner_id=owner
        )
    except ValueError as exc:
        log_event(
            log, "webhook_rejected", level=logging.WARNING, reason="invalid_message",
            channel=body.channel, text_len=len(body.text), error_type=type(exc).__name__,
        )
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    log_event(
        log, "webhook_received", channel=body.channel, text_len=len(body.text),
        conversation_id=result.get("conversation_id"), duplicate=bool(result.get("duplicate")),
    )
    return result


@app.get("/api/conversations")
def api_list_conversations(
    limit: int = 50, offset: int = 0, owner: str | None = Depends(get_owner)
) -> dict:
    return list_conversations(limit=limit, offset=offset, owner_id=owner)


@app.get("/api/conversations/{conversation_id}")
def api_get_conversation(
    conversation_id: int, owner: str | None = Depends(get_owner)
) -> dict:
    row = get_conversation(conversation_id, owner_id=owner)
    if row is None:
        raise HTTPException(status_code=404, detail="conversation_not_found")
    return row


@app.get("/api/conversations/{conversation_id}/messages")
def api_messages(
    conversation_id: int, limit: int = 50, owner: str | None = Depends(get_owner)
) -> dict:
    if get_conversation(conversation_id, owner_id=owner) is None:
        raise HTTPException(status_code=404, detail="conversation_not_found")
    return {"items": list_messages(conversation_id, limit=limit, owner_id=owner)}


@app.post("/api/conversations/{conversation_id}/suggest-reply")
def api_suggest(
    conversation_id: int, owner: str | None = Depends(get_owner)
) -> dict:
    try:
        return suggest_for_conversation_cached(conversation_id, owner_id=owner)
    except LookupError:
        raise HTTPException(status_code=404, detail="conversation_not_found") from None
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.patch("/api/conversations/{conversation_id}/pipeline")
def api_pipeline(
    conversation_id: int, body: PipelinePatch, owner: str | None = Depends(get_owner)
) -> dict:
    try:
        row = set_pipeline_stage(conversation_id, body.stage, owner_id=owner)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    if row is None:
        raise HTTPException(status_code=404, detail="conversation_not_found")
    return row


@app.get("/api/queue")
def api_queue_page(
    status: str | None = None, limit: int = 50, offset: int = 0,
    owner: str | None = Depends(get_owner),
) -> dict:
    try:
        return list_page(status=status, limit=limit, offset=offset, owner_id=owner)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.post("/api/queue/claim", dependencies=[Depends(require_hook_token)])
def api_claim(limit: int = 20) -> dict:
    items = claim_queue(limit=limit)
    return {"count": len(items), "items": items}


@app.post("/api/queue/{queue_id}/status", dependencies=[Depends(require_hook_token)])
def api_queue_status(queue_id: int, body: QueueStatusBody) -> dict:
    try:
        row = set_queue_status(queue_id, body.status, body.note)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    if row is None:
        raise HTTPException(status_code=404, detail="queue_item_not_found")
    return row


@app.get("/demo")
def operator_ui() -> FileResponse:
    index = STATIC_DIR / "index.html"
    if not index.is_file():
        raise HTTPException(status_code=404, detail="ui_not_found")
    return FileResponse(index)


if STATIC_DIR.is_dir():
    app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")

# Control UI (SPA из ui/, адаптирован под демо) + его API.
# Собранный фронт: ../ui/dist (npm run build в ui/). Нет dist — корень отдаёт
# операторское демо из static/, чтобы голый `uvicorn inbox_demo.api:app` жил.
from .control_api import router as _control_router  # noqa: E402

app.include_router(_control_router)

_UI_DIST = Path(__file__).resolve().parent.parent / "ui" / "dist"
if _UI_DIST.is_dir():
    _assets = _UI_DIST / "assets"
    if _assets.is_dir():
        app.mount("/assets", StaticFiles(directory=str(_assets)), name="ui-assets")

    def _spa_index_response(req: Request) -> HTMLResponse:
        # Запрос пришёл через портал-Sso (Traefik forwardAuth ставит X-Auth-User-Id):
        # гейт по UI-токену не показываем — фронт сам ходит в API без токена,
        # а verify_ui_token принимает гейтвейный заголовок.
        html = (_UI_DIST / "index.html").read_text(encoding="utf-8")
        if req.headers.get("x-auth-user-id"):
            html = html.replace("</head>", "<script>window.__PORTAL_GATEWAY_SSO__=true;</script></head>", 1)
        return HTMLResponse(html)

    @app.get("/")
    def spa_index(req: Request):
        index = _UI_DIST / "index.html"
        if index.is_file():
            return _spa_index_response(req)
        raise HTTPException(status_code=404, detail="ui/dist/index.html missing")

    @app.get("/{full_path:path}")
    def spa_fallback(full_path: str, req: Request):
        if full_path.startswith(("api/", "static/", "assets/", "hooks/")) or full_path == "api":
            raise HTTPException(status_code=404)
        index = _UI_DIST / "index.html"
        if index.is_file():
            return _spa_index_response(req)
        raise HTTPException(status_code=404, detail="ui/dist/index.html missing")
else:

    @app.get("/")
    def root_fallback() -> FileResponse:
        return operator_ui()
