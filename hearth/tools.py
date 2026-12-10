"""The harness's own tools: how the agent reaches the inbox, timers, memory and outbox.

They are defined once here, engine-agnostic (a name, a JSON schema, a plain
Python function). Each engine adapter turns them into whatever its SDK wants:
the Claude adapter wraps them as an in-process MCP server, so Claude sees
them as mcp__hearth__send_message and friends.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Callable

from hearth import outbox, timers
from hearth.memory import Memory
from hearth.store import Store

PY_TO_JSON = {str: "string", int: "integer", float: "number", bool: "boolean"}


@dataclass
class Param:
    type: type
    description: str
    required: bool = True


@dataclass
class ToolSpec:
    name: str
    description: str
    params: dict[str, Param]
    handler: Callable[[dict], str]

    def schema(self) -> dict:
        return {
            "type": "object",
            "properties": {k: {"type": PY_TO_JSON[p.type], "description": p.description}
                           for k, p in self.params.items()},
            "required": [k for k, p in self.params.items() if p.required],
        }

    def call(self, args: dict) -> str:
        clean = {}
        for key, p in self.params.items():
            if args.get(key) in (None, ""):
                if p.required:
                    return f"error: missing {key}"
                continue
            try:
                clean[key] = p.type(args[key])
            except (TypeError, ValueError):
                return f"error: {key} must be a {PY_TO_JSON[p.type]}"
        try:
            return self.handler(clean)
        except Exception as error:  # a tool bug must not kill the run
            return f"error: {error}"


@dataclass
class RunContext:
    """What the tools need to know about the run they are part of."""
    store: Store
    memory: Memory
    channel: str
    event_id: int | None = None
    sent: list[str] = field(default_factory=list)  # what send_message delivered during this run


def harness_tools(ctx: RunContext) -> list[ToolSpec]:
    store, memory = ctx.store, ctx.memory

    def send_message(a):
        outbox.put(store, ctx.channel, a["text"], kind="message", event_id=ctx.event_id)
        ctx.sent.append(a["text"])
        store.audit("tool", f"send_message: {a['text'][:200]}", ctx.event_id)
        return "sent"

    def set_timer(a):
        return timers.set_timer(store, a["prompt"], in_minutes=a.get("in_minutes"), at=a.get("at"),
                                channel=ctx.channel)

    def remember(a):
        result = memory.remember(a["fact"], a.get("topic"))
        store.audit("tool", f"remember: {a['fact'][:200]} -> {result}", ctx.event_id)
        return result

    def forget(a):
        result = memory.forget(a["text"])
        store.audit("tool", f"forget: {a['text'][:200]} -> {result}", ctx.event_id)
        return result

    return [
        ToolSpec("send_message",
                 "Message the person right now, while you keep working. Your final reply is delivered "
                 "anyway: use this for a heads-up before slow work, or to speak up from a timer run.",
                 {"text": Param(str, "The message")}, send_message),
        ToolSpec("set_timer",
                 "Wake yourself up once, later. When it fires, a NEW session of you gets `prompt` and "
                 "remembers nothing else, so write the prompt to stand on its own. Give in_minutes or at.",
                 {"prompt": Param(str, "What to do when it fires, self-contained"),
                  "in_minutes": Param(float, "Minutes from now", required=False),
                  "at": Param(str, "Local time like 2026-12-10 18:00", required=False)}, set_timer),
        ToolSpec("create_schedule",
                 "Run `prompt` repeatedly on a cron schedule in local time, e.g. '0 8 * * *' = every day "
                 "at 08:00, '*/30 * * * *' = every 30 minutes. Each run is a fresh session.",
                 {"cron": Param(str, "5-field cron expression"),
                  "prompt": Param(str, "What to do on each run, self-contained")},
                 lambda a: timers.create_schedule(store, a["cron"], a["prompt"], channel=ctx.channel)),
        ToolSpec("list_timers", "List pending follow-ups and schedules.", {},
                 lambda a: timers.list_timers(store)),
        ToolSpec("cancel_timer", "Cancel a follow-up or stop a schedule.",
                 {"timer_id": Param(int, "The timer number")}, lambda a: timers.cancel(store, a["timer_id"])),
        ToolSpec("remember",
                 "Save something worth knowing in future sessions: who the person is, preferences, "
                 "corrections, standing orders. Without topic it goes in MEMORY.md (always loaded); "
                 "with topic, in a note file listed there.",
                 {"fact": Param(str, "One short fact, written to make sense later"),
                  "topic": Param(str, "Optional note name for longer details", required=False)}, remember),
        ToolSpec("recall", "Search memory and recent history for lines mentioning these words.",
                 {"query": Param(str, "Words to look for (empty = all of MEMORY.md)", required=False)},
                 lambda a: memory.recall(a.get("query", ""))),
        ToolSpec("forget", "Remove memory lines containing this text (when something turned out wrong).",
                 {"text": Param(str, "Text that the lines to remove contain")}, forget),
    ]
