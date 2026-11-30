"""Turn errors a tool caller can act on into MCP tool errors with a readable message."""

from __future__ import annotations

from collections.abc import Callable

from mcp.server.mcpserver.exceptions import ToolError

from buzzers_blaster.harness.faults import ToolUnavailable
from buzzers_blaster.llm.cassette import CassetteCorrupt
from buzzers_blaster.llm.gateway import LLMUnavailable
from buzzers_blaster.world.service import UnknownParty

# ValueError: bad input or wrong order of calls; KeyError: unknown id; ToolUnavailable:
# an injected outage (retry later); LLMUnavailable (incl. ReplayMiss): no model answer;
# CassetteCorrupt: the replay cassette is damaged (re-record it).
_CALLER_ERRORS = (
    ValueError, KeyError, UnknownParty, ToolUnavailable, LLMUnavailable, CassetteCorrupt
)


def tool_call[T](fn: Callable[[], T]) -> T:
    """Run ``fn``; re-raise caller-actionable errors as ``ToolError`` (an is_error result
    whose text the caller sees). Anything else is a server bug and stays generic."""
    try:
        return fn()
    except _CALLER_ERRORS as exc:
        message = exc.args[0] if isinstance(exc, KeyError) and exc.args else str(exc)
        raise ToolError(f"{type(exc).__name__}: {message}") from exc
