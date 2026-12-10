"""`hearth`: run the daemon, talk to it, and look inside it.

    hearth run [--engine claude|mock] [--no-web]   the always-on process
    hearth chat                                    talk to it in this terminal
    hearth say "text"                              drop one message in the inbox
    hearth webhook "text" [--source ci]            wake it from a script (background lane)
    hearth status | inbox | outbox | audit | watch
    hearth timers | remind MINUTES "prompt" | schedule "CRON" "prompt" | cancel ID
    hearth approvals | approve ID | deny ID
    hearth memory | policy | check TOOL [ARG]
"""
from __future__ import annotations

import argparse
import json
import logging
import sys
import time

from hearth import config, inbox, outbox, permissions, timers
from hearth.memory import Memory
from hearth.store import Store, from_db, local, utcnow


def _table(rows, cols) -> str:
    if not rows:
        return "(empty)"
    data = [[str(r[c] if r[c] is not None else "") .replace("\n", " ")[:70] for c in cols] for r in rows]
    widths = [max(len(c), *(len(d[i]) for d in data)) for i, c in enumerate(cols)]
    line = lambda vals: "  ".join(v.ljust(w) for v, w in zip(vals, widths))
    return "\n".join([line(cols), line(["-" * w for w in widths]), *map(line, data)])


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(prog="hearth", description="A minimal always-on agent harness.")
    sub = parser.add_subparsers(dest="cmd", required=True)
    run = sub.add_parser("run", help="start the always-on daemon")
    run.add_argument("--engine", choices=["claude", "mock"])
    run.add_argument("--model")
    run.add_argument("--no-web", action="store_true")
    run.add_argument("--port", type=int)
    sub.add_parser("chat", help="chat in this terminal")
    say = sub.add_parser("say", help="put a message in the inbox")
    say.add_argument("text", nargs="+")
    say.add_argument("--channel", default="cli")
    hook = sub.add_parser("webhook", help="wake the agent with a background event")
    hook.add_argument("text", nargs="+")
    hook.add_argument("--source", default="webhook")
    for name in ("status", "outbox", "timers", "approvals", "memory", "policy"):
        sub.add_parser(name)
    for name in ("inbox", "audit"):
        sub.add_parser(name).add_argument("-n", type=int, default=20)
    sub.add_parser("watch", help="follow the audit log live")
    remind = sub.add_parser("remind", help="set a one-shot timer")
    remind.add_argument("minutes", type=float)
    remind.add_argument("prompt", nargs="+")
    sched = sub.add_parser("schedule", help="set a cron schedule")
    sched.add_argument("cron")
    sched.add_argument("prompt", nargs="+")
    for name in ("cancel", "approve", "deny"):
        sub.add_parser(name).add_argument("id", type=int)
    check = sub.add_parser("check", help="dry-run the permission policy")
    check.add_argument("tool")
    check.add_argument("arg", nargs="*")
    args = parser.parse_args(argv)

    settings = config.load(engine=getattr(args, "engine", None), model=getattr(args, "model", None),
                           web_port=getattr(args, "port", None))
    store = Store(settings.db_path)

    if args.cmd == "run":
        logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)-14s %(message)s", datefmt="%H:%M:%S")
        from hearth.daemon import Daemon
        Daemon(settings, web=not args.no_web).run_forever()
    elif args.cmd == "chat":
        from hearth.channels.console import chat
        chat(store)
    elif args.cmd == "say":
        from hearth.channels.common import submit
        print(submit(store, " ".join(args.text), args.channel))
    elif args.cmd == "webhook":
        event_id = inbox.put(store, f"[Webhook from {args.source}] {' '.join(args.text)}", source="webhook",
                             channel=outbox.last_channel(store), lane=inbox.BACKGROUND)
        print(f"queued as inbox #{event_id}")
    elif args.cmd == "status":
        beat = store.kv_get("heartbeat")
        alive = beat and beat != "stopped" and (utcnow() - from_db(beat)).total_seconds() < 10
        print(f"daemon:    {'up' if alive else 'down'} (engine {store.kv_get('engine', '?')}, heartbeat {beat})")
        for table, label in (("events", "inbox"), ("outbox", "outbox"), ("timers", "timers"), ("approvals", "approvals")):
            counts = store.all(f"SELECT status, count(*) AS n FROM {table} GROUP BY status")
            print(f"{label + ':':<10} " + (", ".join(f"{r['status']}={r['n']}" for r in counts) or "empty"))
        print(f"db:        {settings.db_path}\nworkspace: {settings.workspace}")
    elif args.cmd == "inbox":
        print(_table(store.all("SELECT id, source, lane, status, text, reply, created_at FROM events "
                               "ORDER BY id DESC LIMIT ?", (args.n,)), ["id", "source", "lane", "status", "text", "reply"]))
    elif args.cmd == "outbox":
        print(_table(store.all("SELECT * FROM outbox ORDER BY id DESC LIMIT 20"),
                     ["id", "channel", "kind", "status", "text"]))
    elif args.cmd == "audit":
        print(_table(store.all("SELECT * FROM audit ORDER BY id DESC LIMIT ?", (args.n,)),
                     ["id", "at", "event_id", "kind", "detail"]))
    elif args.cmd == "watch":
        last = (store.one("SELECT max(id) AS m FROM audit")["m"] or 0) - 10
        try:
            while True:
                for row in store.all("SELECT * FROM audit WHERE id > ? ORDER BY id", (last,)):
                    print(f"{local(row['at'])}  #{row['event_id'] or '-':<4} {row['kind']:<10} {row['detail']}")
                    last = row["id"]
                time.sleep(0.5)
        except KeyboardInterrupt:
            pass
    elif args.cmd == "timers":
        print(timers.list_timers(store))
    elif args.cmd == "remind":
        print(timers.set_timer(store, " ".join(args.prompt), in_minutes=args.minutes, channel=outbox.last_channel(store)))
    elif args.cmd == "schedule":
        print(timers.create_schedule(store, args.cron, " ".join(args.prompt), channel=outbox.last_channel(store)))
    elif args.cmd == "cancel":
        print(timers.cancel(store, args.id))
    elif args.cmd == "approvals":
        print(_table(store.all("SELECT * FROM approvals ORDER BY id DESC LIMIT 20"),
                     ["id", "status", "channel", "summary", "decided_by"]))
    elif args.cmd in ("approve", "deny"):
        print(permissions.decide(store, args.id, args.cmd == "approve", by="cli"))
    elif args.cmd == "memory":
        print(Memory(settings.memory_dir, settings.history_dir).core())
    elif args.cmd == "policy":
        print(json.dumps(permissions.Policy.load(settings.policy_file).raw, indent=2))
    elif args.cmd == "check":
        policy = permissions.Policy.load(settings.policy_file, settings.workspace)
        arg = " ".join(args.arg)
        key = {"Bash": "command", "WebFetch": "url", "WebSearch": "query"}.get(args.tool, "file_path")
        action, rule = policy.decide(args.tool, {key: arg} if arg else {})
        print(f"{action.upper()}  ({rule})")
    return 0


if __name__ == "__main__":
    sys.exit(main())
