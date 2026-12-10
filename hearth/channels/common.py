"""What every channel does with text the person types."""
from __future__ import annotations

import re

from hearth import inbox, permissions
from hearth.store import Store

APPROVAL = re.compile(r"^\s*/(approve|deny|yes|no)\s+#?(\d+)\s*$", re.I)


def submit(store: Store, text: str, channel: str) -> str:
    """Queue a message for the agent, or answer an approval on the spot.

    Approvals never go through the inbox: the run that asked is blocked waiting
    for the answer, and it holds the chat lane, so a queued "/approve 3" would
    wait behind the very run it is meant to unblock.
    """
    if m := APPROVAL.match(text):
        return permissions.decide(store, int(m.group(2)), m.group(1).lower() in ("approve", "yes"), by=channel)
    event_id = inbox.put(store, text, source=channel, channel=channel)
    return f"queued as inbox #{event_id}"
