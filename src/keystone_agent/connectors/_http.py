"""One request to a Google API: every failure becomes ConnectorAuthError or ToolUnavailable."""
from __future__ import annotations

from collections.abc import Callable

import httpx

from keystone_agent.connectors.base import ConnectorAuthError
from keystone_agent.harness.faults import ToolUnavailable

# connect is per address: a dead IPv6 route must not cost the whole 20 s before IPv4 is tried
TIMEOUT = httpx.Timeout(20.0, connect=4.0)


def call(
    client: httpx.Client, token: Callable[[], str], channel: str, method: str, url: str,
    expect: tuple[int, ...] = (), **kw,
) -> tuple[int, dict]:
    """Returns (status, JSON object). A status in ``expect`` is returned with its body if that is
    a JSON object, else ``{}``."""
    headers = {"Authorization": f"Bearer {token()}"}  # per call so refresh works
    try:
        r = client.request(method, url, headers=headers, **kw)
        if r.status_code in (401, 403):
            raise ConnectorAuthError(f"{channel} {r.status_code}", channel=channel)
        if r.status_code in expect:
            try:
                body = r.json()
            except ValueError:
                body = {}
            return r.status_code, body if isinstance(body, dict) else {}
        if not r.is_success:
            raise ToolUnavailable(f"{channel} HTTP {r.status_code}")
        data = r.json()
    except httpx.HTTPError as e:
        raise ToolUnavailable(f"{channel}: {e}") from e
    except ValueError as e:  # malformed JSON
        raise ToolUnavailable(f"{channel}: bad response body") from e
    if not isinstance(data, dict):
        raise ToolUnavailable(f"{channel}: unexpected response")
    return r.status_code, data
