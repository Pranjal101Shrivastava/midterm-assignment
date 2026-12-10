"""The real brain: Claude through the Claude Agent SDK. Costs a few cents, so it is opt-in:

    HEARTH_LIVE=1 HEARTH_MODEL=haiku pytest tests/test_live_claude.py -s
"""
import os
import threading
import time

import pytest

from hearth import inbox, outbox, permissions
from hearth.channels.common import submit
from hearth.engines.claude import ClaudeEngine
from hearth.permissions import Policy
from hearth.worker import Worker

pytestmark = pytest.mark.skipif(not os.environ.get("HEARTH_LIVE"), reason="set HEARTH_LIVE=1 to call Claude")


@pytest.fixture
def live(settings, store, memory):
    settings.model = os.environ.get("HEARTH_MODEL", "haiku")
    settings.approval_timeout = 60
    return Worker(settings, store, ClaudeEngine(), Policy.load(settings.policy_file, settings.workspace), memory)


def test_claude_uses_harness_tools(live, store):
    submit(store, "My name is Sam and I like green tea; please remember that. Also set a timer to remind "
                  "me to stretch in 30 minutes. Keep your reply to one line.", "cli")
    live.step(inbox.CHAT)
    reply = [m["text"] for m in outbox.take(store, "cli")]
    print("\nreply:", reply)
    assert store.one("SELECT count(*) AS n FROM timers WHERE status = 'pending'")["n"] == 1
    assert "Sam" in live.memory.core()
    assert store.one("SELECT session_id FROM sessions")  # the chat can be resumed


def test_claude_waits_for_approval(live, store):
    submit(store, "Run this exact shell command with the Bash tool: echo secret-handshake . "
                  "Then tell me its output.", "cli")
    run = threading.Thread(target=live.step, args=(inbox.CHAT,))
    run.start()
    approval = None
    for _ in range(600):
        approval = store.one("SELECT * FROM approvals WHERE status = 'pending'")
        if approval:
            break
        time.sleep(0.1)
    assert approval, "Claude never asked to run the command"
    print("\napproval:", approval["summary"])
    permissions.decide(store, approval["id"], True, by="test")
    run.join(120)
    out = [m["text"] for m in outbox.take(store, "cli")]
    print("outbox:", out)
    assert any("secret-handshake" in t for t in out if not t.startswith("Approval #"))
