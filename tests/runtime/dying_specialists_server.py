"""Test fixture: the specialists server plus a tool that kills the process (a dead child)."""
import os

from mcp.server import MCPServer

from keystone_agent.specialists.service import TOOLS

m = MCPServer("dying")
for fn in TOOLS.values():
    m.tool()(fn)


@m.tool()
def die() -> dict:
    os._exit(1)


m.run("stdio")
