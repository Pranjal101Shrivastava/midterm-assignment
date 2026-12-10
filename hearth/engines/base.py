"""The engine interface: the only thing the harness needs from an agent SDK.

An engine takes one prompt, runs the agent loop to the end, and returns the
final text plus a session id that lets the next run continue the conversation.
Two things flow back into the harness while it runs:

  tools  the harness's own tools (send_message, set_timer, remember...): the
         engine must offer them to the model and call `spec.call(args)` when used
  gate   the permission check: the engine must call `gate(tool_name, args)`
         before EVERY tool call, and skip the call if it says no

Anything that can do those three things (Claude Agent SDK, an OpenAI/Gemini/
Antigravity agent SDK, a local model loop) can be the brain. See engines/claude.py
for a real adapter (~100 lines) and engines/mock.py for a scripted one.
"""
from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

from hearth.permissions import Decision
from hearth.tools import ToolSpec


@dataclass
class RunRequest:
    prompt: str
    system: str                              # appended to the engine's own system prompt
    tools: list[ToolSpec]
    gate: Callable[[str, dict], Decision]
    cwd: Path
    session_id: str | None = None            # None = start a new conversation
    model: str | None = None
    timeout: float = 900
    on_event: Callable[[str, str], None] = lambda kind, text: None  # live log: ('tool', 'Bash ...')


@dataclass
class RunResult:
    text: str
    session_id: str
    cost_usd: float = 0.0
    turns: int = 0
    tool_calls: list[str] = field(default_factory=list)


class Engine(ABC):
    name: str = "engine"
    tool_prefix: str = ""   # how the engine names harness tools, e.g. 'mcp__hearth__'

    @abstractmethod
    def run(self, request: RunRequest) -> RunResult: ...


def get_engine(name: str) -> Engine:
    if name == "claude":
        from hearth.engines.claude import ClaudeEngine
        return ClaudeEngine()
    if name == "mock":
        from hearth.engines.mock import MockEngine
        return MockEngine()
    raise ValueError(f"unknown engine {name!r} (try 'claude' or 'mock')")
