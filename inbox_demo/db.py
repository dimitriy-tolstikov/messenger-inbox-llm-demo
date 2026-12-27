from __future__ import annotations

import sqlite3
from contextlib import contextmanager

from .config import db_path

SCHEMA = """
CREATE TABLE IF NOT EXISTS conversations (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    channel TEXT NOT NULL,
    customer_id TEXT NOT NULL,
    pipeline_stage TEXT NOT NULL DEFAULT 'new'
        CHECK (pipeline_stage IN ('new', 'qualified', 'offer', 'won', 'lost')),
    status TEXT NOT NULL DEFAULT 'open'
        CHECK (status IN ('open', 'closed')),
    created_at TEXT NOT NULL DEFAULT (datetime('now')),
    updated_at TEXT NOT NULL DEFAULT (datetime('now')),
    UNIQUE(channel, customer_id)
);

CREATE TABLE IF NOT EXISTS messages (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    conversation_id INTEGER NOT NULL REFERENCES conversations(id),
    direction TEXT NOT NULL CHECK (direction IN ('inbound', 'outbound')),
    external_id TEXT,
    text TEXT NOT NULL,
    created_at TEXT NOT NULL DEFAULT (datetime('now'))
);
CREATE UNIQUE INDEX IF NOT EXISTS idx_messages_external
    ON messages(conversation_id, external_id)
    WHERE external_id IS NOT NULL;
CREATE INDEX IF NOT EXISTS idx_messages_conv ON messages(conversation_id, id);

CREATE TABLE IF NOT EXISTS message_queue (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    conversation_id INTEGER NOT NULL REFERENCES conversations(id),
    message_id INTEGER NOT NULL REFERENCES messages(id),
    status TEXT NOT NULL DEFAULT 'pending'
        CHECK (status IN ('pending', 'processing', 'done', 'skipped', 'failed')),
    note TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL DEFAULT (datetime('now')),
    updated_at TEXT NOT NULL DEFAULT (datetime('now'))
);
CREATE INDEX IF NOT EXISTS idx_queue_pending ON message_queue(status, id);

CREATE TABLE IF NOT EXISTS suggestions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    queue_id INTEGER REFERENCES message_queue(id),
    conversation_id INTEGER NOT NULL REFERENCES conversations(id),
    text TEXT NOT NULL,
    provider TEXT NOT NULL,
    anchor_message_id INTEGER REFERENCES messages(id),
    created_at TEXT NOT NULL DEFAULT (datetime('now'))
);
CREATE INDEX IF NOT EXISTS idx_suggestions_conv ON suggestions(conversation_id, id);

CREATE TABLE IF NOT EXISTS chat_messages (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    channel TEXT NOT NULL,
    direction TEXT NOT NULL CHECK (direction IN ('in', 'out')),
    text TEXT NOT NULL,
    reply_to_id INTEGER REFERENCES chat_messages(id),
    created_at TEXT NOT NULL DEFAULT (datetime('now'))
);
CREATE INDEX IF NOT EXISTS idx_chat_channel ON chat_messages(channel, id);

CREATE TABLE IF NOT EXISTS agent_turns (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    channel TEXT NOT NULL,
    prompt TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'pending'
        CHECK (status IN ('pending', 'running', 'done', 'failed', 'cancelled')),
    session_id TEXT,
    model TEXT NOT NULL DEFAULT '',
    progress TEXT NOT NULL DEFAULT '',
    error TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL DEFAULT (datetime('now')),
    updated_at TEXT NOT NULL DEFAULT (datetime('now'))
);
CREATE INDEX IF NOT EXISTS idx_turns_status ON agent_turns(status, id);

CREATE TABLE IF NOT EXISTS usage_events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    category TEXT NOT NULL,
    category_label TEXT NOT NULL DEFAULT '',
    provider TEXT NOT NULL DEFAULT '',
    model TEXT NOT NULL DEFAULT '',
    input_tokens INTEGER,
    output_tokens INTEGER,
    cache_read_tokens INTEGER NOT NULL DEFAULT 0,
    cache_write_tokens INTEGER NOT NULL DEFAULT 0,
    tokens_unknown INTEGER NOT NULL DEFAULT 1,
    outcome TEXT NOT NULL DEFAULT 'ok',
    duration_ms INTEGER,
    created_at TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS control_settings (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL,
    updated_at TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS control_jobs (
    id INTEGER PRIMARY KEY,
    kind TEXT NOT NULL,
    schedule TEXT NOT NULL,
    text TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'active' CHECK (status IN ('active', 'cancelled'))
);

CREATE TABLE IF NOT EXISTS worker_state (
    name TEXT PRIMARY KEY,
    pid INTEGER,
    heartbeat_at TEXT NOT NULL DEFAULT (datetime('now')),
    info TEXT NOT NULL DEFAULT ''
);
"""

_MIGRATIONS = (
    "ALTER TABLE suggestions ADD COLUMN anchor_message_id INTEGER REFERENCES messages(id)",
)


def connect() -> sqlite3.Connection:
    path = db_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    # api + worker делят одну SQLite: WAL даёт читателям не блокироваться
    # на писателях (worker heartbeat/claim каждые 3s), busy_timeout вместо
    # мгновенного "database is locked", NORMAL — без fsync на каждый коммит.
    conn.execute("PRAGMA journal_mode = WAL")
    conn.execute("PRAGMA busy_timeout = 5000")
    conn.execute("PRAGMA synchronous = NORMAL")
    return conn


@contextmanager
def session(conn: sqlite3.Connection | None = None):
    own = conn is None
    if own:
        conn = connect()
    try:
        yield conn
        if own:
            conn.commit()
    except Exception:
        if own:
            conn.rollback()
        raise
    finally:
        if own:
            conn.close()


_CONTROL_JOBS = (
    (1, "process", "loop · poll 2s", "Харнес-воркер: ходы opencode из UI-чата", "active"),
    (2, "process", "loop · poll 3s", "Воркер очереди сообщений: LLM-подсказки (mock/OpenAI)", "active"),
)


def init_db(conn: sqlite3.Connection | None = None) -> None:
    with session(conn) as c:
        c.executescript(SCHEMA)
        c.executemany(
            "INSERT OR IGNORE INTO control_jobs (id, kind, schedule, text, status)"
            " VALUES (?, ?, ?, ?, ?)",
            _CONTROL_JOBS,
        )
        for sql in _MIGRATIONS:
            try:
                c.execute(sql)
            except sqlite3.OperationalError as exc:
                if "duplicate column" not in str(exc).lower():
                    raise