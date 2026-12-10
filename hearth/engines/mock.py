"""A scripted, offline brain: no API key, no cost, fully deterministic.

It understands a handful of phrasings ("remind me in 2 minutes to...", "remember
that...", "run `ls`") and answers them by calling the SAME harness tools through
the SAME permission gate a real engine would. That makes it good for three
things: the test suite, a demo with no network, and showing that the harness
doesn't care which brain is plugged in.
"""
from __future__ import annotations

import re
import subprocess
import uuid
from pathlib import Path

from hearth.engines.base import Engine, RunRequest, RunResult

UNITS = {"s": 1 / 60, "sec": 1 / 60, "second": 1 / 60, "m": 1, "min": 1, "minute": 1, "h": 60, "hour": 60}


class MockEngine(Engine):
    name = "mock"
    tool_prefix = "mcp__hearth__"
    sessions: dict[str, int] = {}  # session id -> turns so far (lives as long as the process)

    def run(self, request: RunRequest) -> RunResult:
        session_id = request.session_id if request.session_id in self.sessions else str(uuid.uuid4())
        self.sessions[session_id] = self.sessions.get(session_id, 0) + 1
        tools = {t.name: t for t in request.tools}
        calls: list[str] = []

        def use(name: str, args: dict) -> str:
            full = self.tool_prefix + name if name in tools else name
            calls.append(full)
            request.on_event("tool", f"{full} {args}")
            decision = request.gate(full, args)
            if not decision.allowed:
                return f"DENIED: {decision.reason}"
            return tools[name].call(args) if name in tools else self._builtin(name, args, request.cwd)

        message = request.prompt.split("[New message]")[-1].strip()
        if "several messages" in message:  # a batch: answer each line, like a person would
            items = [l[2:] for l in message.splitlines() if l.startswith("- ")]
            text = "\n\n".join(self._think(item, use, request) for item in items)
        else:
            text = self._think(message, use, request)
        return RunResult(text=text, session_id=session_id, turns=self.sessions[session_id], tool_calls=calls)

    def _think(self, message: str, use, request: RunRequest) -> str:
        lines = [l for l in message.splitlines() if l.strip() and not l.startswith("[")]
        body = lines[-1].strip().lstrip("- ") if lines else ""
        low = body.lower()

        if m := re.search(r"\[Webhook from ([^\]]+)\] (.+)", message):
            use("send_message", {"text": f"Heads-up from {m.group(1)}: {m.group(2).strip()}"})
            return "NOTHING"
        if "[Timer]" in message:
            task = message.split("Task:", 1)[-1].strip().split("\n\n")[0].strip()
            if m := re.search(r"`([^`]+)`", task):  # a scheduled check that runs a command
                output = use("Bash", {"command": m.group(1)})
                use("send_message", {"text": f"Scheduled check `{m.group(1)}`:\n{output.strip()[:500]}"})
            else:
                use("send_message", {"text": f"Reminder: {task}"})
            return "NOTHING"

        if m := re.search(r"remind me (?:in )?(\d+(?:\.\d+)?) ?(s|sec|second|m|min|minute|h|hour)s?\b"
                          r"(?: to| that| about)? (.+)", low):
            minutes = float(m.group(1)) * UNITS[m.group(2)]
            return use("set_timer", {"prompt": m.group(3).strip(" ."), "in_minutes": minutes}).replace(
                "timer", "OK, reminder", 1)
        if m := re.search(r"every (\d+) minutes? (?:to )?(.+)", body, re.I):
            return use("create_schedule", {"cron": f"*/{m.group(1)} * * * *", "prompt": m.group(2)})
        if m := re.search(r"every day at (\d{1,2}):(\d{2}) (?:to )?(.+)", body, re.I):
            return use("create_schedule", {"cron": f"{int(m.group(2))} {int(m.group(1))} * * *",
                                           "prompt": m.group(3)})
        if re.search(r"\b(list|show|what)\b.*\b(timers|reminders|schedules)\b", low):
            return use("list_timers", {})
        if m := re.search(r"cancel (?:timer|reminder|schedule) #?(\d+)", low):
            return use("cancel_timer", {"timer_id": int(m.group(1))})
        if m := re.search(r"^(?:please |can you |hey,? )?remember (?:that )?(.+)", body, re.I):
            result = use("remember", {"fact": m.group(1).strip(" .")})
            return f"Got it, I'll remember that. ({result})"
        if m := re.search(r"^(?:please )?forget (?:that )?(.+)", body, re.I):
            return use("forget", {"text": m.group(1).strip(" .")})
        if re.search(r"what do you (remember|know)", low):
            facts = [l[2:] for l in request.system.splitlines() if l.startswith("- ")]
            return ("Here's what I remember:\n" + "\n".join(f"- {f}" for f in facts)) if facts else \
                "I don't have anything in memory yet."
        if m := re.search(r"`([^`]+)`", body):
            output = use("Bash", {"command": m.group(1)})
            return f"$ {m.group(1)}\n{output.strip()}"
        if m := re.search(r"\bread (?:the file )?(\S+)", low):
            return use("Read", {"file_path": m.group(1)})[:2000]

        turns = self.sessions.get(request.session_id or "", 0)
        return (f"(mock brain) You said: {body!r}. I'm the offline stand-in engine; set "
                f"HEARTH_ENGINE=claude for the real agent. Try: 'remind me in 30 seconds to stretch', "
                f"'remember that I like green tea', or 'run `ls`'.")

    @staticmethod
    def _builtin(name: str, args: dict, cwd: Path) -> str:
        if name == "Bash":
            done = subprocess.run(args["command"], shell=True, cwd=cwd, capture_output=True, text=True,
                                  timeout=60)
            return (done.stdout + done.stderr) or f"(exit {done.returncode})"
        if name == "Read":
            path = Path(args["file_path"])
            path = path if path.is_absolute() else cwd / path
            return path.read_text() if path.exists() else f"error: no file {args['file_path']}"
        return f"error: the mock engine has no {name} tool"
