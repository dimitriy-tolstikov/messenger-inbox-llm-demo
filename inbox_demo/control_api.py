"""Control-API для SPA из ui/: тот же контракт, что у assistant.ui_server,
но данные — домен этого демо (очередь сообщений, диалоги, подсказки,
харнес-воркер opencode). Адаптация вместо переноса Viktor-логики:
- vacancy queue   → message_queue мессенджер-инбокса
- tasks           → conversations (статусы ↔ этапы воронки)
- apply-attention → созданные LLM-подсказки
- reminders       → сообщения, требующие внимания (failed/stale)
- scheduled jobs  → воркеры демо (control_jobs)
- usage           → журнал событий: подсказки + ходы харнеса
- chat            → каналы general/sales, ответы пишет harness_worker
"""
from __future__ import annotations

import datetime as _dt
import json
import os
import subprocess
import time
from pathlib import Path

from fastapi import APIRouter, Depends, Header, HTTPException
from pydantic import BaseModel

from . import opencode_models as oc_models
from .config import db_path, get_setting, hook_token, llm_config, opencode_bin, set_setting, ui_token
from .conversations import set_pipeline_stage
from .db import session
from .message_queue import list_page as queue_list_page
from .message_queue import set_queue_status
from .metrics import collect_metrics
from .tenancy import ensure_tenant_seeded, provided_token as _tenancy_provided_token
from .tenancy import resolve_owner_raw
from .token_auth import token_matches

router = APIRouter()

CHANNELS = [
    {"slug": "general", "title": "AI-агент", "desc": "Свободный чат с opencode-воркером"},
    {"slug": "sales", "title": "Продажи", "desc": "Чат с контекстом инбокса и метрик"},
]
_SLUG_SET = {c["slug"] for c in CHANNELS}


def _slug(raw: str | None) -> str:
    s = (raw or "").strip().lower()
    return s if s in _SLUG_SET else "general"


def _provided_token(x_assistent_token: str | None, authorization: str | None) -> str:
    if authorization and authorization.lower().startswith("bearer "):
        return authorization[7:].strip()
    return (x_assistent_token or "").strip()


def verify_ui_token(x_assistent_token: str | None = Header(default=None),
                    authorization: str | None = Header(default=None),
                    x_auth_user_id: str | None = Header(default=None, alias="X-Auth-User-Id"),
                    x_auth_signature: str | None = Header(default=None, alias="X-Auth-Signature"),
                    x_auth_timestamp: str | None = Header(default=None, alias="X-Auth-Timestamp")) -> str | None:
    """Гость (портал-SSO) или оператор (UI-токен): read-only роуты.

    Возвращает разрешённого владельца: guest id / None (оператор, все тенанты) /
    'demo'. Битая подпись гостя → 401 (resolve_owner_raw). Гостю без диалогов —
    ленивый демо-сид его тенанта.
    """
    if x_auth_user_id and x_auth_user_id.strip():
        owner = resolve_owner_raw(
            x_auth_user_id, x_auth_signature, x_auth_timestamp,
            _tenancy_provided_token(x_assistent_token, authorization),
        )
        try:
            ensure_tenant_seeded(owner)
        except Exception:  # noqa: BLE001 — сид не должен ломать чтение
            pass
        return owner
    if not token_matches(_provided_token(x_assistent_token, authorization), ui_token()):
        raise HTTPException(status_code=401, detail="unauthorized")
    return None


def verify_operator(x_assistent_token: str | None = Header(default=None),
                    authorization: str | None = Header(default=None)) -> None:
    """Оператор: только UI-токен, без gateway-bypass. Гость портала сюда не проходит."""
    if not token_matches(_provided_token(x_assistent_token, authorization), ui_token()):
        raise HTTPException(status_code=403, detail="operator_token_required")


def _epoch(ts: str | None) -> float | None:
    if not ts:
        return None
    try:
        dt = _dt.datetime.strptime(ts, "%Y-%m-%d %H:%M:%S").replace(tzinfo=_dt.timezone.utc)
        return dt.timestamp()
    except ValueError:
        return None


def _preview(text: str | None, limit: int = 140) -> str:
    flat = " ".join((text or "").split())
    return flat[:limit] + ("…" if len(flat) > limit else "")


# ---------- агенты / харнес ----------

def _agents_snapshot(owner_id: str | None = None) -> tuple[bool, str, list[dict]]:
    with session() as c:
        if owner_id is None:
            rows = c.execute(
                "SELECT * FROM agent_turns WHERE status = 'running' ORDER BY id ASC"
            ).fetchall()
        else:
            rows = c.execute(
                "SELECT * FROM agent_turns WHERE status = 'running' AND owner_id = ? ORDER BY id ASC",
                (owner_id,),
            ).fetchall()
    agents = []
    for r in rows:
        started = _epoch(r["created_at"])
        agents.append({
            "worker_key": f"harness#{r['id']}",
            "kind_label": "opencode run",
            "channel_slug": r["channel"],
            "model": r["model"],
            "started_at": started,
            "elapsed_s": max(0, int(time.time() - started)) if started else 0,
            "progress": r["progress"],
        })
    progress = "\n\n".join(a["progress"] for a in agents if a["progress"])
    return bool(agents), progress, agents


def _worker_fresh(name: str, max_age_sec: int = 30) -> dict | None:
    with session() as c:
        row = c.execute("SELECT * FROM worker_state WHERE name = ?", (name,)).fetchone()
    if row is None:
        return None
    ts = _epoch(row["heartbeat_at"])
    fresh = ts is not None and (time.time() - ts) <= max_age_sec
    return {"pid": row["pid"], "fresh": fresh, "info": row["info"]}


# ---------- чат ----------

def _serialize_chat(row, reply_to=None) -> dict:
    out = {
        "id": row["id"], "channel": row["channel"], "direction": row["direction"],
        "text": row["text"], "reply_to_id": row["reply_to_id"], "created_at": row["created_at"],
        "voice": {"available": False, "legacy": False},
    }
    out["reply_to"] = (
        {"id": reply_to["id"], "direction": reply_to["direction"], "text": reply_to["text"]}
        if reply_to else None
    )
    return out


def _serialize_chat_rows(rows, owner_id: str | None = None) -> list[dict]:
    """reply_to для всей страницы — одним запросом вместо N+1 (новое соединение на строку)."""
    ids = sorted({r["reply_to_id"] for r in rows if r["reply_to_id"]})
    by_id = {}
    if ids:
        with session() as c:
            if owner_id is None:
                for t in c.execute(
                    f"SELECT * FROM chat_messages WHERE id IN ({','.join('?' * len(ids))})", ids
                ):
                    by_id[t["id"]] = t
            else:
                for t in c.execute(
                    f"SELECT * FROM chat_messages WHERE id IN ({','.join('?' * len(ids))}) AND owner_id = ?",
                    [*ids, owner_id],
                ):
                    by_id[t["id"]] = t
    return [_serialize_chat(r, by_id.get(r["reply_to_id"]) if r["reply_to_id"] else None) for r in rows]


@router.get("/api/chat/channels", dependencies=[Depends(verify_ui_token)])
def chat_channels() -> dict:
    return {"channels": CHANNELS, "default_slug": "general"}


@router.get("/api/chat/unread")
def chat_unread(read: str | None = None, owner: str | None = Depends(verify_ui_token)) -> dict:
    cursors: dict[str, int] = {}
    if read:
        try:
            cursors = {str(k): int(v) for k, v in json.loads(read).items()}
        except Exception as exc:
            raise HTTPException(status_code=400, detail="invalid_read_json") from exc
    per, max_ids, total = {}, {}, 0
    with session() as c:
        for ch in CHANNELS:
            slug = ch["slug"]
            if owner is None:
                mx = c.execute("SELECT COALESCE(MAX(id),0) FROM chat_messages WHERE channel=?", (slug,)).fetchone()[0]
                after = cursors.get(slug, 0)
                n = c.execute(
                    "SELECT COUNT(*) FROM chat_messages WHERE channel=? AND id>?", (slug, after)
                ).fetchone()[0]
            else:
                mx = c.execute("SELECT COALESCE(MAX(id),0) FROM chat_messages WHERE channel=? AND owner_id=?", (slug, owner)).fetchone()[0]
                after = cursors.get(slug, 0)
                n = c.execute(
                    "SELECT COUNT(*) FROM chat_messages WHERE channel=? AND owner_id=? AND id>?", (slug, owner, after)
                ).fetchone()[0]
            per[slug], max_ids[slug], total = n, int(mx), total + n
    return {"channels": per, "total": total, "max_ids": max_ids}


@router.get("/api/chat/messages")
def chat_messages(channel: str | None = None, after_id: int | None = None,
                  before_id: int | None = None, latest: int | None = None,
                  limit: int = 200, owner: str | None = Depends(verify_ui_token)) -> dict:
    slug = _slug(channel)
    lim = max(1, min(limit, 500))
    busy, progress, agents = _agents_snapshot(owner)
    meta = next(c for c in CHANNELS if c["slug"] == slug)
    base = {"chat_id": f"web:{slug}", "channel": slug, "channel_title": meta["title"],
            "agent_busy": busy, "agent_progress": progress, "agents": agents}
    own_where, own_params = (" AND owner_id=?", [owner]) if owner is not None else ("", [])
    with session() as c:
        if before_id is not None:
            rows = c.execute(
                f"SELECT * FROM chat_messages WHERE channel=?{own_where} AND id<? ORDER BY id DESC LIMIT ?",
                (slug, *own_params, before_id, lim)).fetchall()
            rows = list(reversed(rows))
            has_more = bool(rows) and c.execute(
                f"SELECT 1 FROM chat_messages WHERE channel=?{own_where} AND id<? LIMIT 1",
                (slug, *own_params, rows[0]["id"])).fetchone() is not None
            return {**base, "items": _serialize_chat_rows(rows, owner), "has_more_before": has_more}
        if latest is not None:
            rows = c.execute(
                f"SELECT * FROM chat_messages WHERE channel=?{own_where} ORDER BY id DESC LIMIT ?",
                (slug, *own_params, max(1, min(latest, lim)))).fetchall()
            rows = list(reversed(rows))
            return {**base, "items": _serialize_chat_rows(rows, owner),
                    "has_more_before": bool(rows)}
        rows = c.execute(
            f"SELECT * FROM chat_messages WHERE channel=?{own_where} AND id>? ORDER BY id ASC LIMIT ?",
            (slug, *own_params, after_id or 0, lim)).fetchall()
    return {**base, "items": _serialize_chat_rows(rows, owner)}


class ChatSendBody(BaseModel):
    text: str
    channel: str | None = None
    reply_to_id: int | None = None


@router.post("/api/chat/send", dependencies=[Depends(verify_operator)])
def chat_send(payload: ChatSendBody,
              x_auth_user_id: str | None = Header(default=None, alias="X-Auth-User-Id")) -> dict:
    body_text = payload.text.strip()
    if not body_text:
        raise HTTPException(status_code=400, detail="empty_text")
    slug = _slug(payload.channel)
    # Оператор может действовать от имени гостя (заголовок портала в том же запросе);
    # без заголовка — легаси-тенант demo.
    owner = (x_auth_user_id or "").strip() or "demo"
    reply_line = ""
    if payload.reply_to_id is not None:
        with session() as c:
            t = c.execute("SELECT * FROM chat_messages WHERE id=? AND channel=? AND owner_id=?",
                          (payload.reply_to_id, slug, owner)).fetchone()
        if t is None:
            raise HTTPException(status_code=400, detail="invalid_reply_to")
        reply_line = f"[ответ на сообщение #{t['id']}: «{_preview(t['text'], 120)}»]\n"
    with session() as c:
        cur = c.execute(
            "INSERT INTO chat_messages (owner_id, channel, direction, text, reply_to_id) VALUES (?, ?, 'in', ?, ?)",
            (owner, slug, body_text, payload.reply_to_id),
        )
        msg_id = cur.lastrowid
        c.execute("INSERT INTO agent_turns (owner_id, channel, prompt) VALUES (?, ?, ?)",
                  (owner, slug, reply_line + body_text))
        row = c.execute("SELECT * FROM chat_messages WHERE id=?", (msg_id,)).fetchone()
    busy, progress, agents = _agents_snapshot(owner if (x_auth_user_id or "").strip() else None)
    return {"ok": True, "channel": slug, "message": _serialize_chat(row),
            "agent_busy": busy, "agent_progress": progress, "agents": agents}


@router.get("/api/agents")
def agents(owner: str | None = Depends(verify_ui_token)) -> dict:
    busy, _, lst = _agents_snapshot(owner)
    return {"agent_busy": busy, "agents": lst}


@router.post("/api/agent/stop", dependencies=[Depends(verify_operator)])
def agent_stop(x_auth_user_id: str | None = Header(default=None, alias="X-Auth-User-Id")) -> dict:
    owner = (x_auth_user_id or "").strip() or None
    with session() as c:
        if owner is None:
            cur = c.execute(
                "UPDATE agent_turns SET status='cancelled', updated_at=datetime('now')"
                " WHERE status='running'"
            )
        else:
            cur = c.execute(
                "UPDATE agent_turns SET status='cancelled', updated_at=datetime('now')"
                " WHERE status='running' AND owner_id=?",
                (owner,),
            )
        cancelled = cur.rowcount
    if not cancelled:
        return {"ok": True, "message": "активных ходов нет"}
    return {"ok": True, "message": f"отменено ходов: {cancelled}"}


# ---------- очереди (адаптация на домен демо) ----------

@router.get("/api/queues/summary")
def queues_summary(owner: str | None = Depends(verify_ui_token)) -> dict:
    busy, _, _ = _agents_snapshot(owner)
    m = collect_metrics(owner_id=owner)
    with session() as c:
        if owner is None:
            failed = c.execute(
                "SELECT COUNT(*) FROM message_queue WHERE status='failed'").fetchone()[0]
            open_convs = c.execute(
                "SELECT COUNT(*) FROM conversations WHERE status='open'").fetchone()[0]
            pending_turns = c.execute(
                "SELECT COUNT(*) FROM agent_turns WHERE status IN ('pending','running')").fetchone()[0]
        else:
            failed = c.execute(
                "SELECT COUNT(*) FROM message_queue q JOIN conversations cv ON cv.id=q.conversation_id"
                " WHERE q.status='failed' AND cv.owner_id=?", (owner,)).fetchone()[0]
            open_convs = c.execute(
                "SELECT COUNT(*) FROM conversations WHERE status='open' AND owner_id=?",
                (owner,)).fetchone()[0]
            pending_turns = c.execute(
                "SELECT COUNT(*) FROM agent_turns WHERE status IN ('pending','running') AND owner_id=?",
                (owner,)).fetchone()[0]
        jobs_active = c.execute(
            "SELECT COUNT(*) FROM control_jobs WHERE status='active'").fetchone()[0]
    return {
        "agent_busy": busy,
        "vacancy_queue": m["queue"],
        "apply_attention_pending": m["suggestions_total"],
        "tasks_active": open_convs,
        "inbox_unprocessed": pending_turns,
        "reminders_pending": failed,
        "scheduled_jobs_active": jobs_active,
        "summary_lines": [
            f"Агент: {'занят' if busy else 'свободен'}",
            f"Токены: {m['suggestions_total']} подсказок + ходы харнеса",
        ],
    }


@router.get("/api/queues/vacancy")
def queues_vacancy(status: str | None = None, sort: str = "processed",
                   limit: int = 50, offset: int = 0,
                   owner: str | None = Depends(verify_ui_token)) -> dict:
    page = queue_list_page(status=status or None, limit=limit, offset=offset, owner_id=owner)
    items = [{
        "hh_vacancy_id": it["id"], "source": it["channel"], "status": it["status"],
        "note": it["note"], "vacancy_name": _preview(it["message_text"]),
        "employer_name": it["customer_id"], "hh_created_at": it["created_at"],
        "updated_at": it["updated_at"], "url": "/demo",
    } for it in page["items"]]
    return {"items": items, "total": page["total"], "limit": page["limit"], "offset": page["offset"]}


class _SkipBody(BaseModel):
    status: str = "skipped"


@router.post("/api/queues/vacancy/{queue_id}/status", dependencies=[Depends(verify_operator)])
def vacancy_set_status(queue_id: int, payload: _SkipBody) -> dict:
    row = set_queue_status(queue_id, "skipped", note="skip из Control UI")
    if row is None:
        raise HTTPException(status_code=404, detail="not_found")
    return {"ok": True, "item": row}


@router.get("/api/queues/apply-attention")
def queues_suggestions(status: str | None = "pending", limit: int = 50, offset: int = 0,
                       owner: str | None = Depends(verify_ui_token)) -> dict:
    with session() as c:
        if owner is None:
            total = c.execute("SELECT COUNT(*) FROM suggestions").fetchone()[0]
            rows = c.execute(
                "SELECT * FROM suggestions ORDER BY id DESC LIMIT ? OFFSET ?", (limit, offset)
            ).fetchall()
        else:
            total = c.execute(
                "SELECT COUNT(*) FROM suggestions s JOIN conversations cv ON cv.id=s.conversation_id"
                " WHERE cv.owner_id=?", (owner,)).fetchone()[0]
            rows = c.execute(
                "SELECT s.* FROM suggestions s JOIN conversations cv ON cv.id=s.conversation_id"
                " WHERE cv.owner_id=? ORDER BY s.id DESC LIMIT ? OFFSET ?", (owner, limit, offset)
            ).fetchall()
    items = [{
        "id": r["id"], "status": "done", "state": r["provider"],
        "hh_vacancy_id": r["conversation_id"], "error_preview": _preview(r["text"]),
        "updated_at": r["created_at"],
    } for r in rows]
    return {"items": items, "total": total, "limit": limit, "offset": offset}


@router.get("/api/queues/inbox")
def queues_inbox(unprocessed: bool | None = None, limit: int = 80, offset: int = 0,
                 owner: str | None = Depends(verify_ui_token)) -> dict:
    own_where, own_params = (" AND cv.owner_id=?", [owner]) if owner is not None else ("", [])
    with session() as c:
        total = c.execute(
            f"SELECT COUNT(*) FROM messages m JOIN conversations cv ON cv.id=m.conversation_id"
            f" WHERE m.direction='inbound'{own_where}", own_params).fetchone()[0]
        rows = c.execute(
            "SELECT m.id, m.text, m.created_at, cv.channel,"
            " EXISTS(SELECT 1 FROM message_queue q JOIN suggestions s ON s.queue_id=q.id"
            "        WHERE q.message_id=m.id) AS processed"
            f" FROM messages m JOIN conversations cv ON cv.id=m.conversation_id"
            f" WHERE m.direction='inbound'{own_where} ORDER BY m.id DESC LIMIT ? OFFSET ?",
            (*own_params, limit, offset),
        ).fetchall()
    items = [{
        "id": r["id"], "processed": bool(r["processed"]), "source": r["channel"],
        "text_preview": _preview(r["text"]),
    } for r in rows]
    if unprocessed:
        items = [i for i in items if not i["processed"]]
    return {"items": items, "total": total, "limit": limit, "offset": offset}


@router.post("/api/queues/inbox/{message_id}/mark-processed", dependencies=[Depends(verify_operator)])
def inbox_mark_processed(message_id: int) -> dict:
    with session() as c:
        q = c.execute("SELECT id FROM message_queue WHERE message_id=?", (message_id,)).fetchone()
    if q is None:
        raise HTTPException(status_code=404, detail="not_found")
    row = set_queue_status(int(q["id"]), "done", note="отмечено из Control UI")
    return {"ok": True, "item": row}


_STAGE_TO_TASK = {"new": "new", "qualified": "in_progress", "offer": "in_progress",
                  "won": "done", "lost": "cancelled"}
_TASK_TO_STAGE = {"new": "new", "in_progress": "qualified", "done": "won", "cancelled": "lost"}


@router.get("/api/queues/tasks")
def queues_tasks(status: str | None = None, limit: int = 50, offset: int = 0,
                 owner: str | None = Depends(verify_ui_token)) -> dict:
    own_where, own_params = (" WHERE cv.owner_id=?", [owner]) if owner is not None else ("", [])
    with session() as c:
        rows = c.execute(
            "SELECT cv.*, (SELECT text FROM messages m WHERE m.conversation_id=cv.id"
            f" ORDER BY m.id DESC LIMIT 1) AS last_text FROM conversations cv{own_where} ORDER BY cv.id DESC",
            own_params,
        ).fetchall()
    items = []
    for r in rows:
        task_status = _STAGE_TO_TASK.get(r["pipeline_stage"], "new")
        if status and status != "all" and task_status != status:
            continue
        if status is None and task_status in ("done", "cancelled"):
            continue
        items.append({
            "id": r["id"], "status": task_status, "title": r["customer_id"],
            "project": r["channel"], "due_at": r["pipeline_stage"],
            "start_at": r["created_at"], "notes_preview": _preview(r["last_text"]),
        })
    total = len(items)
    return {"items": items[offset:offset + limit], "total": total, "limit": limit, "offset": offset}


class _TaskStatusBody(BaseModel):
    status: str


@router.post("/api/queues/tasks/{conv_id}/status", dependencies=[Depends(verify_operator)])
def task_set_status(conv_id: int, payload: _TaskStatusBody) -> dict:
    stage = _TASK_TO_STAGE.get(payload.status)
    if stage is None:
        raise HTTPException(status_code=400, detail="invalid_status")
    row = set_pipeline_stage(conv_id, stage)
    if row is None:
        raise HTTPException(status_code=404, detail="not_found")
    return {"ok": True, "item": row}


_REM_STATUS = {"pending": "pending", "sent": "pending", "done": "done", "cancelled": "cancelled"}


@router.get("/api/queues/reminders")
def queues_attention(status: str | None = None, limit: int = 50, offset: int = 0,
                     owner: str | None = Depends(verify_ui_token)) -> dict:
    own_where, own_params = (" AND cv.owner_id=?", [owner]) if owner is not None else ("", [])
    with session() as c:
        rows = c.execute(
            "SELECT q.id, q.status, q.updated_at, m.text, cv.customer_id AS project"
            " FROM message_queue q JOIN messages m ON m.id=q.message_id"
            " JOIN conversations cv ON cv.id=q.conversation_id"
            f" WHERE q.status IN ('failed','done','skipped'){own_where} ORDER BY q.id DESC",
            own_params,
        ).fetchall()
    items = []
    for r in rows:
        mapped = {"failed": "pending", "done": "done", "skipped": "cancelled"}[r["status"]]
        if status and status not in ("all",) and _REM_STATUS.get(status) != mapped and mapped != status:
            if not (status == "pending" and mapped == "pending"):
                continue
        items.append({
            "id": r["id"], "status": mapped, "at": r["updated_at"],
            "title": _preview(r["text"]), "project": r["project"], "remind_before": 0,
        })
    total = len(items)
    return {"items": items[offset:offset + limit], "total": total, "limit": limit, "offset": offset}


class _ReminderStatusBody(BaseModel):
    status: str


@router.post("/api/queues/reminders/{queue_id}/status", dependencies=[Depends(verify_operator)])
def reminder_set_status(queue_id: int, payload: _ReminderStatusBody) -> dict:
    target = {"done": "done", "cancelled": "skipped"}.get(payload.status)
    if target is None:
        raise HTTPException(status_code=400, detail="invalid_status")
    row = set_queue_status(queue_id, target, note="обработано из Control UI")
    if row is None:
        raise HTTPException(status_code=404, detail="not_found")
    return {"ok": True, "item": row}


@router.get("/api/queues/scheduled-jobs", dependencies=[Depends(verify_ui_token)])
def queues_jobs(active_only: bool = True) -> dict:
    with session() as c:
        rows = c.execute(
            "SELECT * FROM control_jobs WHERE (? = 0 OR status='active') ORDER BY id",
            (1 if active_only else 0,),
        ).fetchall()
    return {"items": [dict(r) for r in rows]}


@router.post("/api/queues/scheduled-jobs/{job_id}/cancel", dependencies=[Depends(verify_operator)])
def job_cancel(job_id: int) -> dict:
    with session() as c:
        cur = c.execute("UPDATE control_jobs SET status='cancelled' WHERE id=?", (job_id,))
        if not cur.rowcount:
            raise HTTPException(status_code=404, detail="not_found")
        row = c.execute("SELECT * FROM control_jobs WHERE id=?", (job_id,)).fetchone()
    return {"ok": True, "item": dict(row)}


# ---------- usage ----------

@router.get("/api/usage")
def usage(period: str = "today", limit: int = 50, offset: int = 0,
          owner: str | None = Depends(verify_ui_token)) -> dict:
    since = "date('now')" if period != "48h" else "datetime('now','-2 days')"
    own_where, own_params = (" AND owner_id=?", [owner]) if owner is not None else ("", [])
    events: list[dict] = []
    with session() as c:
        for r in c.execute(
            f"SELECT * FROM usage_events WHERE created_at >= {since}{own_where} ORDER BY id DESC",
            own_params,
        ):
            events.append({
                "created_at": r["created_at"], "category": r["category"],
                "category_label": r["category_label"] or r["category"],
                "provider": r["provider"], "model": r["model"],
                "input_tokens": r["input_tokens"] or 0, "output_tokens": r["output_tokens"] or 0,
                "cache_read_tokens": r["cache_read_tokens"], "cache_write_tokens": r["cache_write_tokens"],
                "tokens_unknown": bool(r["tokens_unknown"]), "outcome": r["outcome"],
                "duration_ms": r["duration_ms"],
            })
        sugg_own = " AND cv.owner_id=?" if owner is not None else ""
        for r in c.execute(
            f"SELECT s.created_at, s.provider FROM suggestions s"
            f" JOIN conversations cv ON cv.id=s.conversation_id"
            f" WHERE s.created_at >= {since}{sugg_own} ORDER BY s.id DESC",
            own_params,
        ):
            events.append({
                "created_at": r["created_at"], "category": "suggest",
                "category_label": "Подсказка LLM", "provider": r["provider"], "model": "",
                "input_tokens": 0, "output_tokens": 0, "cache_read_tokens": 0,
                "cache_write_tokens": 0, "tokens_unknown": True, "outcome": "ok",
                "duration_ms": None,
            })
    events.sort(key=lambda e: e["created_at"] or "", reverse=True)
    by_cat: dict[str, dict] = {}
    for e in events:
        b = by_cat.setdefault(e["category_label"], {
            "label": e["category_label"], "event_count": 0, "input_tokens": 0,
            "output_tokens": 0, "cache_read_tokens": 0, "cache_write_tokens": 0,
            "tokens_unknown_count": 0,
        })
        b["event_count"] += 1
        b["input_tokens"] += e["input_tokens"]
        b["output_tokens"] += e["output_tokens"]
        b["cache_read_tokens"] += e["cache_read_tokens"]
        b["cache_write_tokens"] += e["cache_write_tokens"]
        b["tokens_unknown_count"] += 1 if e["tokens_unknown"] else 0
    agg = {
        "event_count": len(events),
        "input_tokens": sum(e["input_tokens"] for e in events),
        "output_tokens": sum(e["output_tokens"] for e in events),
        "cache_read_tokens": sum(e["cache_read_tokens"] for e in events),
        "cache_write_tokens": sum(e["cache_write_tokens"] for e in events),
        "tokens_unknown_count": sum(1 for e in events if e["tokens_unknown"]),
    }
    return {
        "period": period, "period_label": "Сегодня" if period == "today" else "48 часов",
        "aggregate": agg, "categories": list(by_cat.values()),
        "events": {"items": events[offset:offset + limit], "total": len(events),
                   "limit": limit, "offset": offset},
    }


# ---------- settings / models ----------

# INBOX_OPENCODE_BIN сюда не входит: бинарь задаётся только через env деплоя,
# через UI-настройки его менять нельзя (иначе — выполнение произвольного бинаря).
_SETTINGS_FIELDS = [
    ("LLM-подсказки", ["LLM_MODEL", "LLM_BASE_URL", "LLM_REQUESTS_PER_MINUTE"]),
    ("Харнес opencode", ["INBOX_OPENCODE_MODEL"]),
]
_WRITABLE = {k for _, ks in _SETTINGS_FIELDS for k in ks}


def _default_harness_model() -> str:
    return get_setting("INBOX_OPENCODE_MODEL", "") or oc_models.first_model()


def _models_snapshot(refresh: bool = False) -> dict:
    ids = oc_models.list_models(refresh=refresh)
    options = [{
        "id": mid, "label": mid, "free": False, "price": "—",
        "context_limit": 0, "output_limit": 0, "cost_tiers": 1,
    } for mid in ids]
    chain_raw = get_setting("inbox_harness_chain", "")
    chain = [c for c in chain_raw.split(",") if c] or ([_default_harness_model()] if _default_harness_model() else [])
    return {
        "runtime": "opencode",
        "options": options, "all_options": options,
        "allowed_custom": False, "allowed": [],
        "scenarios": [{
            "id": "harness", "label": "Харнес-воркер (UI-чат)",
            "desc": "opencode run; fallback — следующая модель при недоступности",
            "primary": chain[0] if chain else "",
            "fallbacks": chain[1:4],
        }],
    }


@router.get("/api/settings/models", dependencies=[Depends(verify_operator)])
def settings_models(refresh: bool = False) -> dict:
    return _models_snapshot(refresh=refresh)


class _ModelChainBody(BaseModel):
    scenario: str
    primary: str
    fallbacks: list[str] = []


@router.patch("/api/settings/models", dependencies=[Depends(verify_operator)])
def settings_models_patch(payload: _ModelChainBody) -> dict:
    if payload.scenario != "harness" or not payload.primary.strip():
        raise HTTPException(status_code=400, detail="invalid_chain")
    chain = [payload.primary.strip(), *[f.strip() for f in payload.fallbacks if f.strip()]]
    set_setting("inbox_harness_chain", ",".join(chain))
    set_setting("INBOX_OPENCODE_MODEL", chain[0])
    return {"ok": True, "chain": chain}


class _AllowedBody(BaseModel):
    ids: list[str] | None = None


@router.patch("/api/settings/models/allowed", dependencies=[Depends(verify_operator)])
def settings_models_allowed(payload: _AllowedBody) -> dict:
    return {"ok": True}  # демо: предфильтр не используется, каталог отдаётся целиком


@router.get("/api/settings", dependencies=[Depends(verify_operator)])
def settings_get() -> dict:
    cfg = llm_config()
    values = {
        "LLM_MODEL": cfg["model"], "LLM_BASE_URL": cfg["base_url"],
        "LLM_REQUESTS_PER_MINUTE": cfg["rpm"],
        "INBOX_OPENCODE_MODEL": get_setting("INBOX_OPENCODE_MODEL", _default_harness_model()),
    }
    groups = [{"title": title, "fields": [
        {"key": k, "value": values.get(k, ""), "kind": "text"} for k in keys
    ]} for title, keys in _SETTINGS_FIELDS]
    api_key = cfg["api_key"]
    return {
        "groups": groups,
        "readonly": {"DEMO_DB_PATH": str(db_path()), "HOOK_TOKEN (header)": "X-Hook-Token",
                     "INBOX_OPENCODE_BIN": opencode_bin()},
        "masked_secrets": [
            {"key": "LLM_API_KEY", "display": "•••" + api_key[-4:] if len(api_key) > 4 else ("задан" if api_key else "не задан")},
            {"key": "HOOK_TOKEN", "display": "•••" + hook_token()[-4:]},
        ],
        "env_path": os.environ.get("INBOX_ENV_LABEL", ".env / переменные окружения"),
        "models": _models_snapshot(),
    }


class _SettingsPatchBody(BaseModel):
    values: dict[str, str]


@router.patch("/api/settings", dependencies=[Depends(verify_operator)])
def settings_patch(payload: _SettingsPatchBody) -> dict:
    unknown = [k for k in payload.values if k not in _WRITABLE]
    if unknown:
        raise HTTPException(status_code=400, detail="unknown_keys")
    for k, v in payload.values.items():
        set_setting(k, v.strip())
    return {"ok": True, "restart_hints": []}


def _bin_ok() -> dict:
    b = opencode_bin()
    if not Path(b).exists() and "/" in b:
        return {"ok": False, "detail": f"не найден бинарь: {b}"}
    try:
        r = subprocess.run([b, "--version"], capture_output=True, text=True, timeout=10)
        return {"ok": True, "detail": r.stdout.strip().splitlines()[0] if r.stdout.strip() else b}
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "detail": str(exc)}


@router.get("/api/settings/mcp-status", dependencies=[Depends(verify_operator)])
def mcp_status(full: bool = False) -> dict:
    harness = _worker_fresh("harness-worker")
    return {
        "api": {"ok": True, "detail": "FastAPI (inbox_demo.api)"},
        "harness_worker": (
            {"ok": True, "detail": harness["info"] or _bin_ok()["detail"]}
            if harness and harness["fresh"] else _bin_ok()
        ),
        "suggest_worker": {"ok": True, "detail": "python -m inbox_demo.worker"},
    }


# ---------- status / logs / services ----------

def _pid_alive(pid: int | None) -> bool:
    if not pid:
        return False
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False


@router.get("/api/status", dependencies=[Depends(verify_operator)])
def status() -> dict:
    harness = _worker_fresh("harness-worker")
    suggest = _worker_fresh("suggest-worker", max_age_sec=10**9)
    units = {
        "inbox-api": "active",
        "harness-worker": "active" if harness and harness["fresh"] else "inactive",
        "suggest-worker": "active" if suggest and _pid_alive(suggest["pid"]) else "inactive",
    }
    return {
        "agent_busy": _agents_snapshot()[0],
        "harness_pid": harness["pid"] if harness else None,
        "systemd": units,
        "hook": {"ok": True},
        "vacancy_monitor_mcp": {"ok": bool(harness and harness["fresh"])},
        "paths": {"repo": str(Path(__file__).resolve().parent.parent),
                  "data_dir": str(db_path().parent)},
        "queues": queues_summary(owner=None),  # операторский статус — все тенанты
    }


@router.get("/api/logs/{source}", dependencies=[Depends(verify_operator)])
def logs(source: str, tail: int = 200) -> dict:
    if source not in ("harness", "agentd", "worker"):
        raise HTTPException(status_code=404, detail="unknown_source")
    name = "harness-worker.log" if source in ("harness", "agentd") else "suggest-worker.log"
    path = Path(os.environ.get("INBOX_LOG_DIR", "") or db_path().parent) / name
    if not path.is_file():
        return {"source": source, "lines": [f"лог ещё не создан: {path}"],
                "error": "no_log_yet"}
    lines = path.read_text(errors="replace").splitlines()[-tail:]
    return {"source": source, "lines": lines, "error": None}


class _RestartBody(BaseModel):
    force: bool = False


@router.post("/api/services/{unit}/restart", dependencies=[Depends(verify_operator)])
def service_restart(unit: str, body: _RestartBody | None = None) -> dict:
    _ = body or _RestartBody()
    name = unit[:-8] if unit.endswith(".service") else unit
    if name == "inbox-api":
        raise HTTPException(status_code=409, detail="api перезапускается вручную (uvicorn)")
    if name not in ("harness-worker", "suggest-worker"):
        raise HTTPException(status_code=404, detail="unknown_unit")
    state = _worker_fresh(name, max_age_sec=10**9)
    if state and _pid_alive(state["pid"]):
        os.kill(state["pid"], 15)
    mod = "inbox_demo.harness_worker" if name == "harness-worker" else "inbox_demo.worker"
    args = [mod, "--interval", "2"] if "harness" in mod else [mod, "--interval", "3"]
    log_path = db_path().parent / f"{name}.log"
    root = Path(__file__).resolve().parent.parent
    with open(log_path, "ab") as lf:
        subprocess.Popen(
            [os.sys.executable, "-m", *args], cwd=str(root), stdout=lf, stderr=lf,
            env={**os.environ}, start_new_session=True,
        )
    return {"ok": True, "unit": unit}
