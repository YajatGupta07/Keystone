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
    "compare_bids": ({"package", "docs", "currency"}, {"bids"}),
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

    def __init__(self, server: Any, start_timeout: float = 30, call_timeout: float = 30) -> None:
        """``server``: a built ``MCPServer`` (in memory) or ``StdioServerParameters`` (child process).
        A start or a call that takes longer than its timeout fails with ``SpecialistError``."""
        self._server = server
        self._start_timeout, self._call_timeout = start_timeout, call_timeout
        self._loop: asyncio.AbstractEventLoop | None = None
        self._client: Client | None = None
        self._stop: asyncio.Event | None = None
        self._thread: threading.Thread | None = None
        self._task: asyncio.Task | None = None

    @classmethod
    def stdio(cls, command: str, args: list[str], **timeouts: float) -> McpSpecialists:
        return cls(StdioServerParameters(command=command, args=args), **timeouts)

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

        task = self._task = self._loop.create_task(hold())
        self._thread = threading.Thread(
            target=lambda: self._loop.run_until_complete(task), name="specialists-mcp", daemon=True
        )
        self._thread.start()
        if not ready.wait(self._start_timeout) or failed or self._client is None:
            why = failed[0] if failed else f"no answer within {self._start_timeout:g} s"
            self.close()
            raise SpecialistError(f"cannot start the specialists server: {why}")

    def _run(self, make):
        self._start()
        try:
            return asyncio.run_coroutine_threadsafe(make(self._client), self._loop).result(
                timeout=self._call_timeout)
        except Exception as exc:
            self.close()  # a dead or stuck session is dropped: the next call starts a fresh one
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
        loop, thread, task, stop = self._loop, self._thread, self._task, self._stop
        self._loop = self._client = self._thread = self._task = self._stop = None
        if stop is not None:
            loop.call_soon_threadsafe(stop.set)
        if thread is not None:
            thread.join(timeout=5)
            if thread.is_alive() and task is not None:  # stuck in a handshake: cancel it
                loop.call_soon_threadsafe(task.cancel)
                thread.join(timeout=5)
        if not loop.is_running():  # a loop that will not stop is abandoned, never closed under its thread
            loop.close()


def select_tool(step: str, declared: dict[str, tuple[set[str], set[str]]]) -> str | None:
    """The declared tool that serves ``step``: one whose input and output properties cover what
    the step needs (the one named like the step if several do). None: nothing fits (the
    conductor escalates ``specialist_unavailable:<step>``, no silent fallback)."""
    need_in, need_out = STEPS[step]
    fits = [n for n, (i, o) in sorted(declared.items()) if need_in <= i and need_out <= o]
    if step in fits:
        return step
    return fits[0] if len(fits) == 1 else None
