from __future__ import annotations

import os
from contextlib import asynccontextmanager

from fastapi import Depends, FastAPI, Header, HTTPException
from pydantic import BaseModel, Field

from .conversation_queue import claim_pending, count_pending, enqueue_message, set_queue_status
from .db import init_db
from .llm import build_provider, format_transcript
from .store import add_message, get_conversation, get_or_create_conversation, list_messages

TOKEN_HEADER = "X-Demo-Token"


def _check_token(x_demo_token: str | None = Header(default=None)) -> None:
    expected = os.environ.get("DEMO_HOOK_TOKEN", "dev-token-change-me").strip()
    if not x_demo_token or x_demo_token.strip() != expected:
        raise HTTPException(status_code=401, detail="unauthorized")


class InboundMessage(BaseModel):
    channel: str = Field(..., examples=["telegram", "vk", "max"])
    customer_id: str
    text: str


class SuggestRequest(BaseModel):
    conversation_id: int


@asynccontextmanager
async def lifespan(app: FastAPI):
    init_db()
    yield


app = FastAPI(title="Messenger Inbox LLM Demo", version="0.1.0", lifespan=lifespan)


@app.get("/health")
def health() -> dict:
    return {"ok": True, "pending_queue": count_pending()}


@app.post("/hooks/inbound-message", dependencies=[Depends(_check_token)])
def inbound_message(body: InboundMessage) -> dict:
    conv_id = get_or_create_conversation(body.channel, body.customer_id)
    msg_id = add_message(conv_id, "inbound", body.text)
    qid = enqueue_message(conv_id, msg_id)
    return {
        "conversation_id": conv_id,
        "message_id": msg_id,
        "queue_id": qid,
    }


@app.post("/api/suggest-reply")
def suggest_reply(body: SuggestRequest) -> dict:
    conv = get_conversation(body.conversation_id)
    if conv is None:
        raise HTTPException(status_code=404, detail="conversation_not_found")
    messages = list_messages(body.conversation_id)
    if not messages:
        raise HTTPException(status_code=400, detail="no_messages")
    provider = build_provider()
    result = provider.suggest(format_transcript(messages))
    return {
        "conversation_id": body.conversation_id,
        "channel": conv["channel"],
        "customer_id": conv["customer_id"],
        "suggestion": result.text,
        "provider": result.provider,
    }


@app.get("/api/queue/claim")
def api_claim(limit: int = 20, _: None = Depends(_check_token)) -> dict:
    items = claim_pending(limit=limit)
    return {"count": len(items), "items": items}


@app.post("/api/queue/{queue_id}/done", dependencies=[Depends(_check_token)])
def api_queue_done(queue_id: int, note: str = "") -> dict:
    if not set_queue_status(queue_id, "done", note):
        raise HTTPException(status_code=404, detail="queue_item_not_found")
    return {"ok": True, "queue_id": queue_id}