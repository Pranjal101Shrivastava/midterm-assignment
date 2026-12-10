"""The worker: inbox in, agent run, outbox out. This is the agent's whole life cycle.

For each event (or batch of chat messages) it:
  1. handles harness commands itself (/new, /timers, /memory, /help...)
  2. picks a session: the chat resumes its conversation if it was used recently;
     a timer or webhook always gets a fresh session (its prompt stands on its own)
  3. builds the system prompt: what the harness is + MEMORY.md
  4. runs the engine, with the harness tools and the permission gate
  5. puts the reply in the outbox, logs the exchange to history/, records cost in the audit log
A crash in step 4 puts the event back in the inbox once, then fails it and tells the person.
"""
from __future__ import annotations

import logging
from datetime import datetime

from hearth import inbox, outbox, timers
from hearth.config import Settings
from hearth.engines.base import Engine, RunRequest
from hearth.memory import Memory
from hearth.permissions import Gate, Policy
from hearth.store import Store
from hearth.tools import RunContext, harness_tools

log = logging.getLogger("hearth.worker")

SILENT = "NOTHING"

SYSTEM = f"""\
# You are Hearth, an always-on personal agent

You are not running all the time. A harness wakes you for each event (a chat
message, a timer you set, a webhook), you handle it in one run, and you stop.
Between runs you remember nothing except what is in your memory (below) and
files in your workspace.

## Talking to the person
- In a chat run, your final message is delivered to them. Make it a complete,
  short chat message: what you did, what you found, or what you need.
- `send_message` reaches them immediately, mid-run. Use it for a heads-up before
  slow work, not to narrate steps.
- In a timer or webhook run, nobody is waiting. If they should hear something,
  say it with send_message (or in your final message). If there is nothing
  worth telling them, make your final message exactly {SILENT}.

## Acting later
- `set_timer` wakes you once ("remind me in 20 minutes", "check back at 18:00").
- `create_schedule` repeats on a cron schedule in local time ("every morning at 8").
- A timer starts a NEW session that knows nothing of this one: write its prompt
  so it stands on its own (who, what, why). Never promise to do something later
  without setting a timer for it.

## Memory
Save what is worth knowing in a future session (who they are, preferences,
corrections, standing orders) with `remember`, during the run. Use `recall` to
look things up, `forget` to fix mistakes. The conversation log is in history/.

## Permissions
Every tool call is checked by the harness policy. Some actions need the
person's approval: they get asked and your call waits. If something is denied,
don't try another way to get it done. Tell them what you couldn't do.
"""

HELP = """Commands: /new (fresh conversation), /timers, /memory, /status, /help
Approvals: /approve <id>, /deny <id>"""


class Worker:
    def __init__(self, settings: Settings, store: Store, engine: Engine,
                 policy: Policy | None = None, memory: Memory | None = None):
        self.settings, self.store, self.engine = settings, store, engine
        self.policy = policy or Policy.load(settings.policy_file, settings.workspace)
        self.memory = memory or Memory(settings.memory_dir, settings.history_dir)
        self.memory.ensure()

    # -- sessions -----------------------------------------------------------
    def chat_session(self) -> str | None:
        row = self.store.one("""SELECT session_id, (julianday('now') - julianday(updated_at)) * 1440 AS idle
                                FROM sessions WHERE key = 'chat' AND engine = ?""", (self.engine.name,))
        if row and row["idle"] < self.settings.idle_minutes:
            return row["session_id"]
        return None

    def save_session(self, session_id: str) -> None:
        self.store.execute("""INSERT INTO sessions (key, engine, session_id) VALUES ('chat', ?, ?)
                              ON CONFLICT (key) DO UPDATE SET engine = excluded.engine,
                              session_id = excluded.session_id, updated_at = CURRENT_TIMESTAMP""",
                           (self.engine.name, session_id))

    # -- commands -----------------------------------------------------------
    def command(self, text: str) -> str | None:
        word = text.strip().split()[0].lower() if text.strip() else ""
        if word == "/new":
            self.store.execute("DELETE FROM sessions WHERE key = 'chat'")
            self.store.execute("INSERT INTO kv (key, value) VALUES ('last_new', CURRENT_TIMESTAMP) "
                               "ON CONFLICT (key) DO UPDATE SET value = excluded.value")
            return "Started a new conversation."
        if word == "/timers":
            return timers.list_timers(self.store)
        if word == "/memory":
            return self.memory.core()
        if word == "/help":
            return HELP
        if word == "/status":
            counts = {r["status"]: r["n"] for r in self.store.all(
                "SELECT status, count(*) AS n FROM events GROUP BY status")}
            pending_timers = self.store.one("SELECT count(*) AS n FROM timers WHERE status = 'pending'")["n"]
            pending_approvals = self.store.one("SELECT count(*) AS n FROM approvals WHERE status = 'pending'")["n"]
            return (f"engine: {self.engine.name}\ninbox: {counts}\ntimers pending: {pending_timers}\n"
                    f"approvals pending: {pending_approvals}")
        return None

    # -- one run ------------------------------------------------------------
    def build_prompt(self, events) -> tuple[str, str | None]:
        first = events[0]
        now = datetime.now().astimezone().strftime("%A %d %B %Y, %H:%M %Z")
        if len(events) == 1:
            body = first["text"]
        else:
            body = "The person sent several messages. Answer them together:\n" + "\n".join(
                f"- {e['text']}" for e in events)
        header = f"[{first['source']} · {now}]"
        if first["lane"] == inbox.BACKGROUND:
            return (f"{header}\n{body}\n\n[This run was started by a {first['source']}, not by the person. "
                    f"Nobody is waiting. Reply {SILENT} if there is nothing worth telling them.]"), None
        session_id = self.chat_session()
        prompt = f"{header}\n{body}"
        if session_id is None:
            history = inbox.recent_exchanges(self.store, first["id"])
            if history:
                prompt = (f"[Earlier in this chat, for context. Already answered.]\n\n{history}\n\n"
                          f"[New message]\n\n{prompt}")
        return prompt, session_id

    def handle(self, events) -> None:
        first = events[0]
        ids = " ".join(f"#{e['id']}" for e in events)
        channel = first["channel"]
        chat = first["lane"] == inbox.CHAT

        if chat and len(events) == 1 and (answer := self.command(first["text"])) is not None:
            outbox.put(self.store, channel, answer, kind="notice", event_id=first["id"])
            inbox.finish(self.store, events, answer)
            log.info("inbox %s command %s -> outbox", ids, first["text"].split()[0])
            return

        prompt, session_id = self.build_prompt(events)
        log.info("inbox %s -> engine:%s (%s, session %s)", ids, self.engine.name, first["lane"],
                 session_id[:8] if session_id else "new")
        ctx = RunContext(self.store, self.memory, channel, first["id"])
        gate = Gate(self.store, self.policy, channel=channel, event_id=first["id"],
                    timeout=self.settings.approval_timeout)

        def on_event(kind: str, text: str) -> None:
            log.info("  %s: %s", kind, text)
            if kind == "tool":
                self.store.audit("tool", text[:500], first["id"])

        request = RunRequest(prompt=prompt, system=SYSTEM + "\n# Your memory (memory/MEMORY.md)\n\n"
                             + self.memory.core(), tools=harness_tools(ctx), gate=gate,
                             cwd=self.settings.workspace, session_id=session_id, model=self.settings.model,
                             timeout=self.settings.run_timeout, on_event=on_event)
        try:
            result = self.engine.run(request)
        except Exception as error:
            self.store.audit("error", f"run failed: {error}", first["id"])
            if inbox.retry_or_fail(self.store, events, str(error)):
                log.warning("inbox %s failed (%s), back in the queue for one retry", ids, error)
            else:
                log.error("inbox %s failed: %s", ids, error)
                outbox.put(self.store, channel, f"Sorry, that didn't work: {error}", kind="error",
                           event_id=first["id"])
            return

        reply = result.text.strip()
        if chat:
            self.save_session(result.session_id)
            outbox.put(self.store, channel, reply or "(no reply)", kind="reply", event_id=first["id"])
        elif reply and reply != SILENT and reply not in ctx.sent:
            outbox.put(self.store, channel, reply, kind="message", event_id=first["id"])
        inbox.finish(self.store, events, reply)
        self.memory.log(first["source"], "\n".join(e["text"] for e in events),
                        reply + "".join(f"\n(sent: {s})" for s in ctx.sent))
        self.store.audit("run", f"done {ids}: {result.turns} turn(s), tools={result.tool_calls}, "
                                f"cost=${result.cost_usd:.4f}", first["id"])
        log.info("inbox %s done -> outbox  tools=%s cost=$%.4f", ids, result.tool_calls, result.cost_usd)

    def step(self, lane: str) -> bool:
        """Claim and handle one item from a lane. False if the lane was empty."""
        events = inbox.claim(self.store, lane)
        if not events:
            return False
        self.handle(events)
        return True
