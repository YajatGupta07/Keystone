"""The "specialists" MCP server (R77a): the deterministic procurement/schedule specialists as
read-only tools over plain JSON. No world access, no emails: specialists advise, the engine acts.
"""

from __future__ import annotations

import functools

from mcp.server import MCPServer
from mcp_types import ToolAnnotations

from keystone_agent.mcp._errors import tool_call
from keystone_agent.specialists.service import TOOLS

__all__ = ["build_specialists_server"]


def build_specialists_server() -> MCPServer:
    mcp = MCPServer(
        "specialists",
        instructions="Deterministic, read-only specialists (synthetic data): records in, JSON out.",
    )
    for fn in TOOLS.values():
        @functools.wraps(fn)
        def run(*args, _fn=fn, **kwargs):
            return tool_call(lambda: _fn(*args, **kwargs))

        mcp.tool(annotations=ToolAnnotations(readOnlyHint=True))(run)
    return mcp
