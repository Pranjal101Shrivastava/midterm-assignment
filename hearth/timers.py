"""Timers: how the agent acts when nobody is talking to it.

A timer never calls the agent. When one is due, the scheduler writes a row into
the inbox, exactly like a chat message would, and the worker takes it from
there. That keeps one code path for "something woke the agent up".

Two kinds:
  one-shot   "remind me in 20 minutes", "check the build at 18:00"  -> fires once
  schedule   a cron expression, in local time                       -> stays pending, moves to its next run
"""
from __future__ import annotations

from datetime import datetime, timedelta

from hearth import inbox
from hearth.cron import Cron, CronError
from hearth.store import Store, local, to_db, utcnow

MAX_SCHEDULES = 20  # so a confused agent can't flood its own inbox


def next_run(cron: str, after: datetime | None = None) -> str:
    """Next run of a cron expression, counted in local time, as a UTC db time.
    Counted from now, not from the last run: after a long sleep a schedule fires once, not 50 times."""
    after = (after or utcnow()).astimezone()
    return to_db(Cron(cron).next_after(after))


def set_timer(store: Store, prompt: str, *, in_minutes: float | None = None, at: str | None = None,
              channel: str = "cli") -> str:
    if at:
        try:
            due = datetime.fromisoformat(at)
        except ValueError:
            return "error: `at` must look like 2026-12-10 18:00 (local time)"
        if due.tzinfo is None:
            due = due.astimezone()
    elif in_minutes is not None:
        due = utcnow() + timedelta(minutes=float(in_minutes))
    else:
        return "error: give in_minutes or at"
    if due < utcnow() - timedelta(seconds=5):
        return "error: that time has already passed"
    row = store.one("INSERT INTO timers (prompt, due_at, channel) VALUES (?, ?, ?) RETURNING *",
                    (prompt, to_db(due), channel))
    store.audit("timer", f"set #{row['id']} for {row['due_at']}: {prompt}")
    return f"timer #{row['id']} set for {local(row['due_at'])}"


def create_schedule(store: Store, cron: str, prompt: str, channel: str = "cli") -> str:
    try:
        due = next_run(cron)
    except CronError as error:
        return f"error: {error}"
    count = store.one("SELECT count(*) AS n FROM timers WHERE cron IS NOT NULL AND status = 'pending'")["n"]
    if count >= MAX_SCHEDULES:
        return f"error: already {count} schedules; cancel one first"
    row = store.one("INSERT INTO timers (prompt, due_at, cron, channel) VALUES (?, ?, ?, ?) RETURNING *",
                    (prompt, due, cron, channel))
    store.audit("timer", f"schedule #{row['id']} ({cron}): {prompt}")
    return f"schedule #{row['id']} set ({cron}), first run {local(row['due_at'])}"


def list_timers(store: Store) -> str:
    rows = store.all("SELECT * FROM timers WHERE status = 'pending' ORDER BY due_at")
    return "\n".join(
        f"#{t['id']} next {local(t['due_at'])}" + (f" (repeats: {t['cron']})" if t["cron"] else "")
        + f": {t['prompt']}" for t in rows) or "no timers"


def cancel(store: Store, timer_id: int) -> str:
    n = store.execute("UPDATE timers SET status = 'cancelled' WHERE id = ? AND status = 'pending'",
                      (int(timer_id),)).rowcount
    if n:
        store.audit("timer", f"cancelled #{timer_id}")
    return f"timer #{timer_id} cancelled" if n else f"no pending timer #{timer_id}"


def fire_due(store: Store, now: datetime | None = None) -> list[int]:
    """Move every due timer into the inbox. One transaction: a crash can't lose or double a timer."""
    now = now or utcnow()
    fired = []
    db = store.db
    db.execute("BEGIN IMMEDIATE")
    try:
        for t in db.execute("SELECT * FROM timers WHERE status = 'pending' AND due_at <= ?",
                            (to_db(now),)).fetchall():
            if t["cron"]:
                db.execute("UPDATE timers SET due_at = ?, fired = fired + 1 WHERE id = ?",
                           (next_run(t["cron"], now), t["id"]))
                what = f"[Timer] Your schedule #{t['id']} ({t['cron']}) fired"
            else:
                db.execute("UPDATE timers SET status = 'fired', fired = fired + 1 WHERE id = ?", (t["id"],))
                what = f"[Timer] A follow-up you set (timer #{t['id']}) fired"
            event_id = inbox.put(store, f"{what}. Task: {t['prompt']}", source="timer", channel=t["channel"])
            db.execute("INSERT INTO audit (event_id, kind, detail) VALUES (?, 'timer', ?)",
                       (event_id, f"fired #{t['id']} -> inbox event #{event_id}"))
            fired.append(event_id)
        db.execute("COMMIT")
    except BaseException:
        db.execute("ROLLBACK")
        raise
    return fired
