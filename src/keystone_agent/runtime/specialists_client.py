"""How the conductor reaches its specialists (R77a): one interface, two transports.

``InProcess`` (default) calls ``specialists.service`` directly; ``McpSpecialists`` is an MCP
client session to the ``specialists`` server (in memory, or a child process over stdio). Both
take and return plain JSON, so a result is the same on either. The engine stays synchronous:
the MCP client is async, so ``McpSpecialists`` runs it on one private event-loop thread and
each call blocks on ``run_coroutine_threadsafe(...).result()``. Nothing else touches that loop.
"""

from __future__ import annotations

import asyncio
import inspect
import json
import threading
from typing import Any, Protocol

from mcp import Client, StdioServerParameters

from keystone_agent.specialists.service import TOOLS

__all__ = ["InProcess", "McpSpecialists", "SpecialistError", "Specialists", "select_tool"]

# step -> (input properties, output properties) a tool must declare to serve it
STEPS: dict[str, tuple[set[str], set[str]]] = {
    "find_vendors": ({"parties", "equipment_class"}, {"vendors"}),
    "compare_bids": ({"package", "docs"}, {"bids"}),
    "spec_check": ({"doc", "spec"}, {"doc_id", "checks"}),
    "reconcile": ({"package", "docs", "spec", "today"}, {"chosen", "findings"}),
    "cross_check_dates": ({"vendor_ship", "carrier_pickup"}, {"ok", "reasons"}),
}


class SpecialistError(Exception):
    """The specialist could not answer (transport down, tool error, bad input)."""


class Specialists(Protocol):
    transport: str

    def tools(self) -> dict[str, tuple[set[str], set[str]]]:
        """Declared tools: name -> (input property names, output property names)."""

    def call(self, name: str, args: dict) -> dict: ...


def _json(args: dict) -> dict:
    return json.loads(json.dumps(args, default=str))


class InProcess:
    transport = "inproc"

    def tools(self) -> dict[str, tuple[set[str], set[str]]]:
        return {
            n: (set(inspect.signature(f).parameters), set(f.__annotations__["return"].model_fields))
            for n, f in TOOLS.items()
        }

    def call(self, name: str, args: dict) -> dict:
        try:
            return TOOLS[name](**_json(args)).model_dump(mode="json")
        except (KeyError, TypeError, ValueError) as exc:
            raise SpecialistError(f"{name}: {type(exc).__name__}: {exc}") from exc


class McpSpecialists:
    transport = "mcp"

    def __init__(self, server: Any) -> None:
        """``server``: a built ``MCPServer`` (in memory) or ``StdioServerParameters`` (child process)."""
        self._server = server
        self._loop: asyncio.AbstractEventLoop | None = None
        self._client: Client | None = None
        self._stop: asyncio.Event | None = None
        self._thread: threading.Thread | None = None

    @classmethod
    def stdio(cls, command: str, args: list[str]) -> McpSpecialists:
        return cls(StdioServerParameters(command=command, args=args))

    def _start(self) -> None:
        if self._loop is not None:
            return
        self._loop = asyncio.new_event_loop()
        ready = threading.Event()
        failed: list[BaseException] = []

        async def hold() -> None:  # one task enters and leaves the session (anyio scopes need that)
            self._stop = asyncio.Event()
            try:
                async with Client(self._server) as client:
                    self._client = client
                    ready.set()
                    await self._stop.wait()
            except BaseException as exc:  # noqa: BLE001
                failed.append(exc)
                ready.set()

        self._thread = threading.Thread(
            target=lambda: self._loop.run_until_complete(hold()), name="specialists-mcp", daemon=True
        )
        self._thread.start()
        ready.wait()
        if failed or self._client is None:
            self.close()
            raise SpecialistError(f"cannot start the specialists server: {failed[0] if failed else 'no session'}")

    def _run(self, make):
        self._start()
        try:
            return asyncio.run_coroutine_threadsafe(make(self._client), self._loop).result(timeout=120)
        except Exception as exc:
            raise SpecialistError(f"{type(exc).__name__}: {exc}") from exc

    def tools(self) -> dict[str, tuple[set[str], set[str]]]:
        listed = self._run(lambda c: c.list_tools()).tools
        return {
            t.name: (set(t.input_schema.get("properties", {})), set((t.output_schema or {}).get("properties", {})))
            for t in listed
        }

    def call(self, name: str, args: dict) -> dict:
        result = self._run(lambda c: c.call_tool(name, _json(args)))
        if result.is_error or result.structured_content is None:
            text = " ".join(getattr(b, "text", "") for b in result.content)
            raise SpecialistError(f"{name}: {text or 'no structured result'}")
        return result.structured_content

    def close(self) -> None:
        if self._loop is None:
            return
        if self._stop is not None:
            self._loop.call_soon_threadsafe(self._stop.set)
        if self._thread is not None:
            self._thread.join(timeout=30)
        self._loop.close()
        self._loop = self._client = self._stop = self._thread = None


def select_tool(step: str, declared: dict[str, tuple[set[str], set[str]]]) -> str | None:
    """The declared tool that serves ``step``: one whose input and output properties cover what
    the step needs (the one named like the step if several do). None: nothing fits (the
    conductor escalates ``specialist_unavailable:<step>``, no silent fallback)."""
    need_in, need_out = STEPS[step]
    fits = [n for n, (i, o) in sorted(declared.items()) if need_in <= i and need_out <= o]
    if step in fits:
        return step
    return fits[0] if len(fits) == 1 else None
