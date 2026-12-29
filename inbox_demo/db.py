from __future__ import annotations

import sqlite3
from contextlib import contextmanager

from .config import db_path

SCHEMA = """
CREATE TABLE IF NOT EXISTS conversations (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    owner_id TEXT NOT NULL DEFAULT 'demo',
    channel TEXT NOT NULL,
    customer_id TEXT NOT NULL,
    pipeline_stage TEXT NOT NULL DEFAULT 'new'
        CHECK (pipeline_stage IN ('new', 'qualified', 'offer', 'won', 'lost')),
    status TEXT NOT NULL DEFAULT 'open'
        CHECK (status IN ('open', 'closed')),
    created_at TEXT NOT NULL DEFAULT (datetime('now')),
    updated_at TEXT NOT NULL DEFAULT (datetime('now')),
    UNIQUE(owner_id, channel, customer_id)
);
CREATE INDEX IF NOT EXISTS idx_conv_owner_updated
    ON conversations(owner_id, updated_at DESC);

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
    owner_id TEXT NOT NULL DEFAULT 'demo',
    channel TEXT NOT NULL,
    direction TEXT NOT NULL CHECK (direction IN ('in', 'out')),
    text TEXT NOT NULL,
    reply_to_id INTEGER REFERENCES chat_messages(id),
    created_at TEXT NOT NULL DEFAULT (datetime('now'))
);
CREATE INDEX IF NOT EXISTS idx_chat_channel ON chat_messages(channel, id);
CREATE INDEX IF NOT EXISTS idx_chat_owner_channel ON chat_messages(owner_id, channel, id);

CREATE TABLE IF NOT EXISTS agent_turns (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    owner_id TEXT NOT NULL DEFAULT 'demo',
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
CREATE INDEX IF NOT EXISTS idx_turns_owner_status ON agent_turns(owner_id, status, id);

CREATE TABLE IF NOT EXISTS usage_events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    owner_id TEXT NOT NULL DEFAULT 'demo',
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
    "ALTER TABLE chat_messages ADD COLUMN owner_id TEXT NOT NULL DEFAULT 'demo'",
    "ALTER TABLE agent_turns ADD COLUMN owner_id TEXT NOT NULL DEFAULT 'demo'",
    "ALTER TABLE usage_events ADD COLUMN owner_id TEXT NOT NULL DEFAULT 'demo'",
)

_CONVERSATIONS_NEW = """
CREATE TABLE conversations_new (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    owner_id TEXT NOT NULL DEFAULT 'demo',
    channel TEXT NOT NULL,
    customer_id TEXT NOT NULL,
    pipeline_stage TEXT NOT NULL DEFAULT 'new'
        CHECK (pipeline_stage IN ('new', 'qualified', 'offer', 'won', 'lost')),
    status TEXT NOT NULL DEFAULT 'open'
        CHECK (status IN ('open', 'closed')),
    created_at TEXT NOT NULL DEFAULT (datetime('now')),
    updated_at TEXT NOT NULL DEFAULT (datetime('now')),
    UNIQUE(owner_id, channel, customer_id)
)
"""


def _maybe_rebuild_conversations(c: sqlite3.Connection) -> None:
    """Старая схема conversations без owner_id: пересоздать таблицу с сохранением данных.

    UNIQUE(channel, customer_id) → UNIQUE(owner_id, channel, customer_id) нельзя
    сделать ALTER'ом, поэтому rebuild. Идемпотентно: свежая БД уже в новой форме.
    """
    row = c.execute(
        "SELECT sql FROM sqlite_master WHERE type='table' AND name='conversations'"
    ).fetchone()
    if row is None:
        return
    sql = str(row[0] or "")
    cols = [r[1] for r in c.execute("PRAGMA table_info(conversations)").fetchall()]
    if "owner_id" in cols and "UNIQUE(owner_id" in sql.replace(" ", ""):
        return
    common = [col for col in ("id", "channel", "customer_id", "pipeline_stage",
                              "status", "created_at", "updated_at") if col in cols]
    owner_expr = "owner_id" if "owner_id" in cols else "'demo'"
    # FK дочерних таблиц ссылаются на conversations(id): переименование после
    # пересоздания должно сохранить id, иначе FK OFF на время rebuild.
    c.execute("PRAGMA foreign_keys = OFF")
    try:
        c.execute("DROP TABLE IF EXISTS conversations_new")
        c.execute(_CONVERSATIONS_NEW)
        c.execute(
            f"INSERT INTO conversations_new ({', '.join([*common, 'owner_id'])}) "
            f"SELECT {', '.join([*common, owner_expr])} FROM conversations"
        )
        c.execute("DROP TABLE conversations")
        c.execute("ALTER TABLE conversations_new RENAME TO conversations")
        c.execute(
            "CREATE INDEX IF NOT EXISTS idx_conv_owner_updated"
            " ON conversations(owner_id, updated_at DESC)"
        )
    finally:
        c.execute("PRAGMA foreign_keys = ON")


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


def _apply_migrations(c: sqlite3.Connection) -> None:
    for sql in _MIGRATIONS:
        try:
            c.execute(sql)
        except sqlite3.OperationalError as exc:
            # duplicate column — уже применена; no such table — свежая БД,
            # таблицу создаст SCHEMA ниже сразу в новой форме.
            if "duplicate column" not in str(exc).lower() and "no such table" not in str(exc).lower():
                raise


def init_db(conn: sqlite3.Connection | None = None) -> None:
    with session(conn) as c:
        _maybe_rebuild_conversations(c)
        # Миграции — ДО SCHEMA: в ней индексы по owner_id, а в существующей БД
        # колонку добавляет только ALTER выше (no such column на executescript).
        _apply_migrations(c)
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