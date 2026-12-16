"""Google Sheets over plain httpx: read a range, write single cells. Not a channel (nothing
is delivered or polled); `keystone import --sheet` and `keystone sheet-sync` use it."""
from __future__ import annotations

from collections.abc import Callable
from urllib.parse import quote

import httpx

from keystone_agent.connectors._http import TIMEOUT, call

API = "https://sheets.googleapis.com/v4/spreadsheets"


class SheetsClient:
    def __init__(self, token: Callable[[], str], client: httpx.Client | None = None) -> None:
        self._token = token
        self._client = client or httpx.Client(timeout=TIMEOUT)

    def read(self, spreadsheet_id: str, range: str) -> list[list[str]]:
        """The cells of ``range`` as text (the way the sheet shows them). Trailing empty cells
        and rows are not returned by Google, so rows can be ragged."""
        url = f"{API}/{quote(spreadsheet_id, safe='')}/values/{quote(range, safe='')}"
        _, data = call(self._client, self._token, "sheets", "GET", url)
        values = data.get("values", [])
        return [[str(c) for c in row] for row in values] if isinstance(values, list) else []

    def update_cells(self, spreadsheet_id: str, updates: list[tuple[str, str]]) -> None:
        """Write ``(a1, value)`` cells as typed text (RAW: nothing is run as a formula)."""
        if not updates:
            return
        body = {"valueInputOption": "RAW",
                "data": [{"range": a1, "values": [[value]]} for a1, value in updates]}
        url = f"{API}/{quote(spreadsheet_id, safe='')}/values:batchUpdate"
        call(self._client, self._token, "sheets", "POST", url, json=body)
