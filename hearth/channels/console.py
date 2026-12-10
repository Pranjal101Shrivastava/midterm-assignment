"""The terminal channel: `hearth chat`.

Your lines go into the inbox (channel 'cli'); a background thread prints
whatever the outbox holds for 'cli': replies, mid-run messages, timer
reminders and approval requests. Close it, and messages wait in the outbox
until you open it again.
"""
from __future__ import annotations

import sys
import threading
import time

from hearth import outbox
from hearth.channels.common import submit
from hearth.store import Store

COLORS = {"reply": "\033[36m", "message": "\033[35m", "approval": "\033[33m", "notice": "\033[2m",
          "error": "\033[31m"}
RESET = "\033[0m"


def _paint(kind: str, text: str) -> str:
    if not sys.stdout.isatty():
        return f"hearth [{kind}]> {text}"
    return f"{COLORS.get(kind, '')}hearth [{kind}]>{RESET} {text}"


def deliver_forever(store: Store, channel: str, stop: threading.Event) -> None:
    while not stop.is_set():
        for message in outbox.take(store, channel):
            print("\r" + _paint(message["kind"], message["text"]) + "\nyou> ", end="", flush=True)
        stop.wait(0.3)


def chat(store: Store, channel: str = "cli") -> None:
    heartbeat = store.kv_get("heartbeat")
    print("Hearth chat. /help for commands, /approve N or /deny N for approvals, Ctrl-D to leave.")
    if not heartbeat or heartbeat == "stopped":
        print("(the daemon isn't running: messages will wait in the inbox until `hearth run` starts)")
    stop = threading.Event()
    threading.Thread(target=deliver_forever, args=(store, channel, stop), daemon=True).start()
    try:
        while True:
            line = input("you> ").strip()
            if line:
                status = submit(store, line, channel)
                if not status.startswith("queued"):
                    print(_paint("notice", status))
    except (EOFError, KeyboardInterrupt):
        print()
    finally:
        time.sleep(0.4)
        stop.set()
