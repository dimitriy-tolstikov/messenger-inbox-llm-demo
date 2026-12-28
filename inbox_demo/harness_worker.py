"""Харнес-воркер Control UI: ходы `opencode run` по заявкам из чата.

Адаптация паттерна agentd из старшего Assistent под это демо:
очередь ходов живёт в таблице agent_turns, воркер забирает pending,
гоняет opencode в неинтерактивном JSON-режиме (сессия на канал чата),
пишет прогресс в ход и финальный ответ — сообщением в тот же канал.
Отмена: API ставит turn.status='cancelled', воркер на ходу завершает процесс.
"""
from __future__ import annotations

import argparse
import json
import logging
import os
import subprocess
import time

from .config import get_setting, opencode_bin
from .db import init_db, session
from .logging_config import configure_logging

log = logging.getLogger("inbox_demo.harness_worker")

_PREAMBLE = (
    "Ты — AI-агент демо «Единый инбокс мессенджеров + LLM-подсказки менеджеру» "
    "(Python/FastAPI/SQLite, inbox_demo в этом репозитории). "
    "Отвечай кратко и по делу на русском. Не выдумывай данные, которых нет "
    "в контексте ниже. Контекст инбокса на момент хода:\n\n{context}\n\n"
    "Сообщение оператора:\n{prompt}"
)


def _heartbeat(info: str = "") -> None:
    with session() as c:
        c.execute(
            "INSERT INTO worker_state (name, pid, heartbeat_at, info) VALUES ('harness-worker', ?, datetime('now'), ?)"
            " ON CONFLICT(name) DO UPDATE SET pid = excluded.pid,"
            " heartbeat_at = datetime('now'), info = excluded.info",
            (os.getpid(), info),
        )


def _inbox_context(owner_id: str = "demo") -> str:
    with session() as c:
        convs = c.execute(
            "SELECT cv.id, cv.channel, cv.customer_id, cv.pipeline_stage,"
            " (SELECT text FROM messages m WHERE m.conversation_id = cv.id ORDER BY m.id DESC LIMIT 1) AS last_text"
            " FROM conversations cv WHERE cv.owner_id = ? ORDER BY cv.id DESC LIMIT 5",
            (owner_id,),
        ).fetchall()
        q = dict(c.execute(
            "SELECT q.status, COUNT(*) n FROM message_queue q"
            " JOIN conversations cv ON cv.id = q.conversation_id"
            " WHERE cv.owner_id = ? GROUP BY q.status",
            (owner_id,),
        ).fetchall())
        sugg = c.execute(
            "SELECT COUNT(*) FROM suggestions s JOIN conversations cv ON cv.id = s.conversation_id"
            " WHERE cv.owner_id = ?",
            (owner_id,),
        ).fetchone()[0]
    lines = [f"Очередь сообщений: {q or '{}'}; подсказок создано: {sugg}."]
    for r in convs:
        lines.append(
            f"- диалог #{r['id']} [{r['channel']}] {r['customer_id']}, этап {r['pipeline_stage']}: {r['last_text'] or ''}"
        )
    return "\n".join(lines)


def build_command(prompt: str, model: str, session_id: str | None) -> list[str]:
    cmd = [opencode_bin(), "run", "--format", "json", "--archived", "--auto", "--model", model]
    if session_id:
        cmd.extend(["--session", session_id])
    cmd.append(prompt)
    return cmd


def default_model() -> str:
    raw = get_setting("INBOX_OPENCODE_MODEL", "").strip()
    if raw:
        return raw
    return ""  # пусто — воркер возьмёт первую из каталога через models


def _set_turn(turn_id: int, **kw) -> None:
    cols = ", ".join(f"{k} = ?" for k in kw)
    with session() as c:
        c.execute(
            f"UPDATE agent_turns SET {cols}, updated_at = datetime('now') WHERE id = ?",
            (*kw.values(), turn_id),
        )


def _turn_status(turn_id: int) -> str:
    with session() as c:
        row = c.execute("SELECT status FROM agent_turns WHERE id = ?", (turn_id,)).fetchone()
    return str(row["status"]) if row else "missing"


def process_turn(turn: dict, model: str) -> None:
    turn_id = int(turn["id"])
    channel = str(turn["channel"])
    owner_id = str(turn.get("owner_id") or "demo")
    session_key = f"harness_session:{owner_id}:{channel}"
    session_id = get_setting(session_key, "") or None
    prompt = _PREAMBLE.format(context=_inbox_context(owner_id), prompt=turn["prompt"])
    cmd = build_command(prompt, model, session_id)
    _set_turn(turn_id, status="running", model=model, progress="⏳ Запуск opencode…")
    log.info("turn %s: %s (session=%s)", turn_id, model, session_id)
    started = time.monotonic()
    chunks: list[str] = []
    progress_tail = ""
    tokens = {"input": 0, "output": 0, "cache_read": 0, "cache_write": 0}
    new_session = session_id
    error = ""
    proc = subprocess.Popen(
        cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, bufsize=1
    )
    assert proc.stdout is not None
    cancelled = False
    try:
        for line in proc.stdout:
            if _turn_status(turn_id) == "cancelled":
                cancelled = True
                proc.terminate()
                break
            line = line.strip()
            if not line.startswith("{"):
                continue
            try:
                ev = json.loads(line)
            except json.JSONDecodeError:
                continue
            part = ev.get("part") or {}
            if ev.get("sessionID") or part.get("sessionID"):
                new_session = str(ev.get("sessionID") or part.get("sessionID"))
            etype = str(ev.get("type") or "")
            if etype == "text" and isinstance(part.get("text"), str) and part["text"]:
                chunks.append(str(part["text"]))  # text-события opencode — дельты
                progress_tail = "".join(chunks)
                _set_turn(turn_id, progress=progress_tail[-2000:])
            elif etype == "tool_use":
                progress_tail = f"🔧 {part.get('tool') or 'tool'}"
                _set_turn(turn_id, progress=progress_tail)
            if etype == "step_finish":
                t = (part.get("tokens") or {})
                tokens["input"] += int(t.get("input") or 0)
                tokens["output"] += int(t.get("output") or 0)
                cache = t.get("cache") or {}
                tokens["cache_read"] += int(cache.get("read") or 0)
                tokens["cache_write"] += int(cache.get("write") or 0)
            if "error" in ev and ev["error"]:
                error = str(ev["error"])[:500]
        proc.wait(timeout=30)
    except Exception as exc:  # noqa: BLE001 — воркер не должен падать от одного хода
        error = f"{type(exc).__name__}: {exc}"
        proc.kill()
    duration_ms = int((time.monotonic() - started) * 1000)
    text = "".join(chunks).strip()
    if new_session:
        from .config import set_setting

        set_setting(session_key, new_session)
    known = tokens["input"] + tokens["output"] > 0
    with session() as c:
        c.execute(
            "INSERT INTO usage_events (owner_id, category, category_label, provider, model, input_tokens,"
            " output_tokens, cache_read_tokens, cache_write_tokens, tokens_unknown, outcome, duration_ms)"
            " VALUES (?, 'harness', 'Ход агента', 'opencode', ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                owner_id,
                model,
                tokens["input"] or None,
                tokens["output"] or None,
                tokens["cache_read"],
                tokens["cache_write"],
                0 if known else 1,
                "cancelled" if cancelled else ("failed" if error and not text else "ok"),
                duration_ms,
            ),
        )
    if cancelled:
        _set_turn(turn_id, status="cancelled", progress="⏹ Остановлено оператором", error="")
        log.info("turn %s cancelled", turn_id)
        return
    if text:
        with session() as c:
            c.execute(
                "INSERT INTO chat_messages (owner_id, channel, direction, text) VALUES (?, ?, 'out', ?)",
                (owner_id, channel, text),
            )
        _set_turn(turn_id, status="done", progress=text[-2000:], error="")
        log.info("turn %s done (%d ms, %d chars)", turn_id, duration_ms, len(text))
    else:
        _set_turn(turn_id, status="failed", progress="", error=error or f"opencode завершился без текста (exit {proc.returncode})")
        log.warning("turn %s failed: %s", turn_id, error)


def claim_next_turn() -> dict | None:
    with session() as c:
        row = c.execute(
            "SELECT * FROM agent_turns WHERE status = 'pending' ORDER BY id ASC LIMIT 1"
        ).fetchone()
        if row is None:
            return None
        c.execute("UPDATE agent_turns SET status = 'running', updated_at = datetime('now') WHERE id = ?", (row["id"],))
        return dict(row)


def process_batch(model: str) -> int:
    turn = claim_next_turn()
    if turn is None:
        return 0
    process_turn(turn, model)
    return 1


def main() -> None:
    configure_logging()
    parser = argparse.ArgumentParser(description="Харнес-воркер opencode для Control UI")
    parser.add_argument("--once", action="store_true", help="один ход и выход")
    parser.add_argument("--interval", type=float, default=2.0)
    parser.add_argument("--model", default="")
    args = parser.parse_args()
    init_db()
    model = (args.model or default_model()).strip()
    if not model:
        from .opencode_models import first_model

        model = first_model()
    log.info("harness worker pid=%s model=%s bin=%s", os.getpid(), model, opencode_bin())
    _heartbeat(f"model={model}")
    if args.once:
        log.info("processed %s", process_batch(model))
        return
    while True:
        try:
            n = process_batch(model)
            _heartbeat(f"model={model} last_batch={n}")
        except Exception:  # noqa: BLE001
            log.exception("harness loop error")
            _heartbeat("error")
        time.sleep(max(0.5, args.interval))


if __name__ == "__main__":
    main()
