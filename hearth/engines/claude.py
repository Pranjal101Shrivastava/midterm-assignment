"""Claude as the brain, through the Claude Agent SDK (Claude Code as a library).

What the adapter maps:
  harness tools  -> an in-process MCP server ("hearth"): Claude sees mcp__hearth__send_message etc.
  gate           -> the SDK's `can_use_tool` callback. Nothing is pre-approved (allowed_tools=[])
                    and no settings files are loaded (setting_sources=[]), so the harness policy is
                    the single source of truth for what the agent may do.
  session        -> `resume=<session_id>`; the id comes back on the ResultMessage

Auth: whatever the bundled Claude Code CLI uses: CLAUDE_CODE_OAUTH_TOKEN (from
`claude setup-token`, best on a server), ANTHROPIC_API_KEY, or your local login.
"""
from __future__ import annotations

import asyncio

from hearth.engines.base import Engine, RunRequest, RunResult
from hearth.tools import ToolSpec

# Built-in Claude Code tools the agent gets. Claude Code's own scheduling and
# notification tools are left out on purpose: they only live inside one
# session, so they'd silently never fire. Timers belong to the harness.
BUILTIN_TOOLS = ["Read", "Write", "Edit", "Glob", "Grep", "Bash", "WebSearch", "WebFetch"]


def _sdk_tool(spec: ToolSpec):
    from claude_agent_sdk import tool

    @tool(spec.name, spec.description, spec.schema())
    async def handler(args):
        text = await asyncio.to_thread(spec.call, args)
        result = {"content": [{"type": "text", "text": text}]}
        if text.startswith("error"):
            result["is_error"] = True
        return result

    return handler


class ClaudeEngine(Engine):
    name = "claude"
    tool_prefix = "mcp__hearth__"

    def run(self, request: RunRequest) -> RunResult:
        try:
            return asyncio.run(asyncio.wait_for(self._run(request), request.timeout))
        except RuntimeError as error:
            # The saved session is gone (cleaned up, or another machine): start fresh once.
            if request.session_id and "conversation" in str(error).lower():
                request.on_event("engine", f"session {request.session_id} not found, starting a new one")
                request.session_id = None
                return asyncio.run(asyncio.wait_for(self._run(request), request.timeout))
            raise
        except asyncio.TimeoutError:
            raise RuntimeError(f"agent run timed out after {request.timeout:.0f}s") from None

    async def _run(self, request: RunRequest) -> RunResult:
        from claude_agent_sdk import (AssistantMessage, ClaudeAgentOptions, ClaudeSDKClient,
                                      PermissionResultAllow, PermissionResultDeny, ResultMessage,
                                      TextBlock, ToolUseBlock, create_sdk_mcp_server)

        server = create_sdk_mcp_server("hearth", "1.0.0", [_sdk_tool(s) for s in request.tools])

        async def can_use_tool(tool_name, tool_input, context):
            decision = await asyncio.to_thread(request.gate, tool_name, tool_input)
            if decision.allowed:
                return PermissionResultAllow(updated_input=tool_input)
            return PermissionResultDeny(message=decision.reason)

        options = ClaudeAgentOptions(
            system_prompt={"type": "preset", "preset": "claude_code", "append": request.system},
            tools=BUILTIN_TOOLS,
            mcp_servers={"hearth": server},
            allowed_tools=[],
            setting_sources=[],
            permission_mode="default",
            can_use_tool=can_use_tool,
            cwd=str(request.cwd),
            model=request.model,
            resume=request.session_id,
        )
        calls, result = [], None
        async with ClaudeSDKClient(options=options) as client:
            await client.query(request.prompt)
            async for message in client.receive_response():
                if isinstance(message, AssistantMessage):
                    for block in message.content:
                        if isinstance(block, ToolUseBlock):
                            calls.append(block.name)
                            request.on_event("tool", f"{block.name} {str(block.input)[:160]}")
                        elif isinstance(block, TextBlock) and block.text.strip():
                            request.on_event("thinking-aloud", block.text.strip()[:160])
                elif isinstance(message, ResultMessage):
                    result = message
        if result is None:
            raise RuntimeError("the agent exited without a result")
        if result.is_error:
            raise RuntimeError(result.result or "; ".join(result.errors or []) or result.subtype)
        return RunResult(text=result.result or "", session_id=result.session_id,
                         cost_usd=result.total_cost_usd or 0.0, turns=result.num_turns, tool_calls=calls)
