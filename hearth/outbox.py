"""The outbox: everything the agent says, until a channel delivers it.

The agent never talks to a channel directly. It writes a row here (its final
reply, or a send_message mid-run), and whichever channel owns that name picks
it up and marks it sent. If no channel is listening (the terminal is closed),
the message waits: nothing is lost while you're away.
"""
from __future__ import annotations

from hearth.store import Store


def put(store: Store, channel: str, text: str, kind: str = "reply", event_id: int | None = None) -> int:
    row = store.one("INSERT INTO outbox (channel, kind, text, event_id) VALUES (?, ?, ?, ?) RETURNING id",
                    (channel, kind, text, event_id))
    return row["id"]


def take(store: Store, channel: str):
    """Claim every pending message for a channel, oldest first, and mark it sent."""
    return store.all("""UPDATE outbox SET status = 'sent', sent_at = CURRENT_TIMESTAMP
                        WHERE channel = ? AND status = 'pending' RETURNING *""", (channel,))


def last_channel(store: Store, default: str = "cli") -> str:
    """Where the person last talked to us: messages the agent starts itself go there."""
    row = store.one("SELECT channel FROM events WHERE lane = 'chat' ORDER BY id DESC LIMIT 1")
    return row["channel"] if row else default
