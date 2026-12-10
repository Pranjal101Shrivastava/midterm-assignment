"""The inbox: the one way to wake the agent.

A chat message, a timer firing and a webhook all become the same thing, a row
in `events`. The worker never needs to know who is talking: it just takes the
oldest pending row from a lane, runs the agent, and marks it done.
"""
from __future__ import annotations

from hearth.store import Store

CHAT, BACKGROUND = "chat", "background"


def put(store: Store, text: str, source: str = "cli", channel: str | None = None,
        lane: str | None = None) -> int:
    """Queue something for the agent. Returns the event id."""
    if lane is None:
        lane = BACKGROUND if source in ("timer", "webhook") else CHAT
    row = store.one("INSERT INTO events (source, channel, lane, text) VALUES (?, ?, ?, ?) RETURNING id",
                    (source, channel or source, lane, text))
    return row["id"]


def claim(store: Store, lane: str):
    """Take the oldest pending event in a lane, atomically. None if there is none.

    For the chat lane, every other pending message on the same channel is claimed
    with it ("hi" / "one more thing" / "actually..." become one run): that's batching.
    Returns a list of rows (oldest first) or None.
    """
    first = store.one("""
        UPDATE events SET status = 'processing', attempts = attempts + 1
        WHERE id = (SELECT id FROM events WHERE status = 'pending' AND lane = ? ORDER BY id LIMIT 1)
        RETURNING *""", (lane,))
    if first is None:
        return None
    batch = [first]
    if lane == CHAT and not first["text"].startswith("/"):
        batch += store.all("""
            UPDATE events SET status = 'processing', attempts = attempts + 1
            WHERE status = 'pending' AND lane = 'chat' AND channel = ? AND substr(text, 1, 1) != '/'
              AND id > ?
              AND id < (SELECT coalesce(min(id), 1e18) FROM events
                        WHERE status = 'pending' AND channel = ? AND substr(text, 1, 1) = '/')
            RETURNING *""", (first["channel"], first["id"], first["channel"]))
    return sorted(batch, key=lambda e: e["id"])


def finish(store: Store, events, reply: str, status: str = "done") -> None:
    store.db.executemany(
        "UPDATE events SET status = ?, reply = ?, finished_at = CURRENT_TIMESTAMP WHERE id = ?",
        [(status, reply, e["id"]) for e in events])


def retry_or_fail(store: Store, events, error: str, max_attempts: int = 2) -> bool:
    """A run crashed. Put the events back once; after that they fail. True if retried."""
    if all(e["attempts"] < max_attempts for e in events):
        store.db.executemany("UPDATE events SET status = 'pending' WHERE id = ?", [(e["id"],) for e in events])
        return True
    finish(store, events, error, status="failed")
    return False


def recover(store: Store) -> int:
    """Crash recovery: whatever a dead daemon left 'processing' goes back in the queue."""
    return store.execute("UPDATE events SET status = 'pending' WHERE status = 'processing'").rowcount


def recent_exchanges(store: Store, before_id: int, limit: int = 3) -> str:
    """The last few chat exchanges, for a fresh session to pick up the thread."""
    rows = store.all("""SELECT text, reply FROM events
                        WHERE lane = 'chat' AND status = 'done' AND id < ? AND substr(text, 1, 1) != '/'
                          AND id > (SELECT coalesce(max(id), 0) FROM events WHERE trim(text) = '/new')
                        ORDER BY id DESC LIMIT ?""", (before_id, limit))
    return "\n\n".join(f"Person: {r['text']}\nYou: {(r['reply'] or '')[:800]}" for r in reversed(rows))
