"""The harness's state: one SQLite file shared by every process.

The daemon, the CLI and the web channel all open their own connection to it.
WAL mode lets readers carry on while one writer writes, and every status change
is a single UPDATE ... RETURNING, so two processes can never claim the same row.

    events     the inbox: everything that wakes the agent (a message, a timer, a webhook)
    outbox     everything the agent says, until a channel delivers it
    timers     one-shot follow-ups and cron schedules
    approvals  tool calls waiting for a human yes/no
    sessions   the engine's conversation id, so the chat can be resumed
    audit      an append-only log of every tool call and permission decision
    kv         small bits of state (the daemon's heartbeat)
"""
from __future__ import annotations

import sqlite3
import threading
from datetime import datetime, timezone
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS events (
    id          INTEGER PRIMARY KEY,
    source      TEXT NOT NULL,                     -- who woke the agent: 'cli', 'web', 'timer', 'webhook'...
    channel     TEXT NOT NULL,                     -- where the answer goes
    lane        TEXT NOT NULL DEFAULT 'chat',      -- 'chat' (a person is waiting) | 'background'
    text        TEXT NOT NULL,
    status      TEXT NOT NULL DEFAULT 'pending',   -- pending -> processing -> done | failed
    reply       TEXT,
    attempts    INTEGER NOT NULL DEFAULT 0,
    created_at  TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    finished_at TEXT
);
CREATE INDEX IF NOT EXISTS events_status ON events (status, lane, id);

CREATE TABLE IF NOT EXISTS outbox (
    id         INTEGER PRIMARY KEY,
    channel    TEXT NOT NULL,
    kind       TEXT NOT NULL DEFAULT 'reply',      -- reply | message | approval | notice | error
    text       TEXT NOT NULL,
    event_id   INTEGER,
    status     TEXT NOT NULL DEFAULT 'pending',    -- pending -> sent
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    sent_at    TEXT
);
CREATE INDEX IF NOT EXISTS outbox_pending ON outbox (channel, status, id);

CREATE TABLE IF NOT EXISTS timers (
    id         INTEGER PRIMARY KEY,
    prompt     TEXT NOT NULL,                      -- what the agent should do when it fires
    due_at     TEXT NOT NULL,                      -- UTC, 'YYYY-MM-DD HH:MM:SS'
    cron       TEXT,                               -- set for a repeating schedule (local time)
    channel    TEXT NOT NULL DEFAULT 'cli',        -- who to tell
    status     TEXT NOT NULL DEFAULT 'pending',    -- pending -> fired | cancelled (a schedule stays pending)
    fired      INTEGER NOT NULL DEFAULT 0,         -- how many times it has fired
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS approvals (
    id         INTEGER PRIMARY KEY,
    event_id   INTEGER,
    channel    TEXT NOT NULL,
    tool       TEXT NOT NULL,
    input      TEXT NOT NULL,                      -- JSON
    summary    TEXT NOT NULL,                      -- what the agent wants, as a person reads it
    status     TEXT NOT NULL DEFAULT 'pending',    -- pending -> approved | denied | expired
    decided_by TEXT,
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    decided_at TEXT
);

CREATE TABLE IF NOT EXISTS sessions (
    key        TEXT PRIMARY KEY,
    engine     TEXT NOT NULL,
    session_id TEXT NOT NULL,
    updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS audit (
    id       INTEGER PRIMARY KEY,
    at       TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    event_id INTEGER,
    kind     TEXT NOT NULL,                        -- tool | permission | run | timer | error
    detail   TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS kv (
    key   TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
"""

DB_TIME = "%Y-%m-%d %H:%M:%S"  # the format SQLite's CURRENT_TIMESTAMP uses (UTC)


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def to_db(moment: datetime) -> str:
    if moment.tzinfo is None:
        moment = moment.astimezone()  # naive means local time
    return moment.astimezone(timezone.utc).strftime(DB_TIME)


def from_db(text: str) -> datetime:
    return datetime.strptime(text, DB_TIME).replace(tzinfo=timezone.utc)


def local(text: str) -> str:
    """A db time as the person reads it: 'Wed 09 Dec 18:00' in local time."""
    return from_db(text).astimezone().strftime("%a %d %b %H:%M:%S")


def connect(path: Path) -> sqlite3.Connection:
    path.parent.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(path, isolation_level=None, timeout=30, check_same_thread=False)
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA journal_mode=WAL")
    db.execute("PRAGMA busy_timeout=30000")
    db.executescript(SCHEMA)
    return db


class Store:
    """One connection per thread: sqlite connections must not be shared across threads."""

    def __init__(self, path: Path):
        self.path = path
        self._local = threading.local()
        connect(path).close()  # create the schema once, up front

    @property
    def db(self) -> sqlite3.Connection:
        conn = getattr(self._local, "conn", None)
        if conn is None:
            conn = self._local.conn = connect(self.path)
        return conn

    def execute(self, sql: str, params=()):
        return self.db.execute(sql, params)

    def one(self, sql: str, params=()):
        return self.db.execute(sql, params).fetchone()

    def all(self, sql: str, params=()):
        return self.db.execute(sql, params).fetchall()

    def audit(self, kind: str, detail: str, event_id: int | None = None) -> None:
        self.execute("INSERT INTO audit (event_id, kind, detail) VALUES (?, ?, ?)", (event_id, kind, detail))

    def kv_set(self, key: str, value: str) -> None:
        self.execute("INSERT INTO kv (key, value) VALUES (?, ?) "
                     "ON CONFLICT (key) DO UPDATE SET value = excluded.value", (key, value))

    def kv_get(self, key: str, default: str | None = None) -> str | None:
        row = self.one("SELECT value FROM kv WHERE key = ?", (key,))
        return row["value"] if row else default
