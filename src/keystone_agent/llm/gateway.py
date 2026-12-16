"""The single door every model call goes through.

Forces schema-valid JSON (repairing at most twice), and records/replays calls via cassettes.
"""

import json
import math
import os
import re
import sys
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal, Protocol, TypeVar

import httpx
from pydantic import BaseModel, ValidationError

from keystone_agent.config import Price, ProviderConfig
from keystone_agent.llm.cassette import Cassette, RawCompletion

__all__ = [
    "CallRecord",
    "FakeProvider",
    "Gateway",
    "LLMOutputInvalid",
    "LLMProvider",
    "LLMUnavailable",
    "OpenAICompatProvider",
    "RawCompletion",
    "ReplayMiss",
    "make_fallback",
    "make_provider",
    "read_keys",
]

T = TypeVar("T", bound=BaseModel)

PARAMS = {"temperature": 0.0, "seed": 0}
_RETRY_STATUS = (429, 503)
_BACKOFF_START, _BACKOFF_CAP, _MIN_WAIT = 2.0, 60.0, 1.0
# Per address tried: with a dead IPv6 route the system waits 21 s before it tries IPv4 (seen on Windows).
CONNECT_S = 3.0
_SLOW_CONNECT_S = 15.0
# With a usable fallback, a rate-limited provider is waited for this long before the fallback answers.
_WAIT_WITH_FALLBACK_S = 10.0
_OUT_GUESS = 2000  # output tokens assumed per call when pacing (recorded planner calls use 1-2K)
_DUR = re.compile(r"(\d+(?:\.\d+)?)(ms|h|m|s)")
_DUR_S = {"ms": 0.001, "s": 1.0, "m": 60.0, "h": 3600.0}


def _duration_s(text: str) -> float:
    """Groq reset headers: "18.562s", "1m2.5s", "250ms". Raises ValueError if unparseable."""
    parts = _DUR.findall(text)
    if not parts or "".join(a + u for a, u in parts) != text.strip():
        raise ValueError(text)
    return sum(float(a) * _DUR_S[u] for a, u in parts)


class LLMUnavailable(Exception):
    """The provider could not be reached or returned an error. ``retry_after_s``: the
    provider's own hint for when to retry, when it gave one. ``quota``: provider busy (quota
    or overload), the one case the gateway retries on its fallback."""

    def __init__(self, *args: object, retry_after_s: float | None = None, quota: bool = False) -> None:
        super().__init__(*args)
        self.retry_after_s = retry_after_s
        # provider busy: rate/daily quota, or overload (HTTP 503 still returned after the retries).
        # Worth trying a fallback provider; connection errors and 4xx/5xx other than these are not.
        self.quota = quota


class ReplayMiss(LLMUnavailable):
    """Replay mode found no cassette entry for a request."""


class LLMOutputInvalid(Exception):
    """The model never produced schema-valid output within the repair budget."""

    def __init__(self, last_text: str, errors: str, record: "CallRecord | None" = None):
        super().__init__(f"LLM output invalid after repairs: {errors}")
        self.last_text = last_text
        self.errors = errors
        self.record = record  # the calls and tokens spent, so callers still count them


class LLMProvider(Protocol):
    name: str
    model: str

    def complete(self, messages: list[dict], schema: dict, temperature: float) -> RawCompletion: ...


class OpenAICompatProvider:
    name = "openai_compat"

    def __init__(
        self,
        base_url: str,
        model: str,
        api_key: str | list[str] | None,
        timeout: float = 300,
        transport: httpx.BaseTransport | None = None,
        max_retry_wait_s: float = 300,
        sleep: Callable[[float], None] = time.sleep,
        clock: Callable[[], float] = time.monotonic,
        max_retry_attempts: int = 20,
        reasoning_effort: str | None = None,
        send_seed: bool = True,
        deadline_s: float = 600,
    ):
        self.deadline_s = deadline_s  # hard wall-clock cap on one complete(), waits and requests
        self.reasoning_effort = reasoning_effort
        self.send_seed = send_seed  # Gemini's OpenAI endpoint rejects "seed" with HTTP 400
        self.clock = clock
        self.max_retry_attempts = max_retry_attempts
        self.max_retry_wait_s = max_retry_wait_s
        self.sleep = sleep
        self.waited_s = 0.0  # rate-limit sleeps so far; the gateway leaves them out of latency
        self.base_url = base_url.rstrip("/")
        self.model = model
        self.keys = [api_key] if isinstance(api_key, str) else list(api_key or [])
        self.api_key = self.keys[0] if self.keys else None
        self._cool: dict[int, float] = {}  # key index -> clock time it may be used again
        self._dead: set[int] = set()  # keys the provider rejected with 401/403
        self._pace: dict[int, dict[str, tuple[float, float]]] = {}  # key -> {"tokens"|"requests": (remaining, reset_at)}
        self._rr = 0
        self.timeout = timeout
        self.transport = transport
        self._client: httpx.Client | None = None

    def _http(self) -> httpx.Client:
        """One client for the provider's life: a kept connection saves the set-up on every call."""
        if self._client is None:
            self._client = httpx.Client(timeout=self.timeout, transport=self.transport,
                                        limits=httpx.Limits(keepalive_expiry=120))
        return self._client

    def _note_limits(self, idx: int, resp: httpx.Response, now: float) -> None:
        """Record the provider's per-key rate-limit headers (Groq's x-ratelimit-*); absent or
        unparseable headers leave the key unpaced."""
        for kind in ("tokens", "requests"):
            try:
                rem = float(resp.headers[f"x-ratelimit-remaining-{kind}"])
                reset = _duration_s(resp.headers[f"x-ratelimit-reset-{kind}"])
            except (KeyError, ValueError):
                self._pace.get(idx, {}).pop(kind, None)
                continue
            self._pace.setdefault(idx, {})[kind] = (rem, now + reset)

    def _pace_until(self, k: int, now: float, est: float) -> float:
        """Clock time key ``k`` can take a request of ~``est`` tokens (0 if free now or unknown)."""
        until = 0.0
        for kind, need in (("tokens", est), ("requests", 1.0)):
            rem, reset_at = self._pace.get(k, {}).get(kind, (math.inf, 0.0))
            if rem < need and reset_at > now:
                until = max(until, reset_at)
        return until

    def _pick(self, now: float, est: float = 0.0) -> int | None:
        """Next live key (round-robin) that is not cooling and has room for ~``est`` tokens;
        None if no key is free."""
        n = len(self.keys)
        for i in range(n):
            k = (self._rr + i) % n
            if k not in self._dead and self._cool.get(k, 0.0) <= now and self._pace_until(k, now, est) <= now:
                self._rr = (k + 1) % n
                return k
        return None

    def _post_with_backoff(
        self, client: httpx.Client, body: dict, deadline_s: float | None = None
    ) -> httpx.Response:
        """POST, waiting out HTTP 429/503, within one ``complete()`` call (the gateway's repair
        loop may call it again, each with a fresh budget).

        With several keys, a 429/503 cools that key until its ``retry-after`` and the request
        goes straight to the next free key; a 401/403 kills the key for the process. Only when
        every live key is cooling does it sleep, until the earliest frees.

        Each wait is the ``retry-after`` seconds if the server gives them, else 2 s doubling to
        a 60 s cap, and never under 1 s. Gives up with LLMUnavailable after
        ``max_retry_attempts`` retries, or before a wait that would take the elapsed time
        (request time plus sleeps, on the monotonic clock) past ``max_retry_wait_s``.
        """
        deadline_s = self.deadline_s if deadline_s is None else min(self.deadline_s, deadline_s)
        start = self.clock()
        attempt = 0
        limited = False  # a 429/503 came back in this call
        est = len(json.dumps(body)) / 4 + _OUT_GUESS  # rough tokens this request will use
        keys = self.keys or [None]  # no key: one anonymous slot, no auth header
        n = len(keys)
        while True:
            now = self.clock()
            if now - start >= deadline_s:
                raise LLMUnavailable(f"no answer within the {deadline_s:g}s call deadline")
            k = self._pick(now, est) if self.keys else 0
            if k is None and self.keys:
                live = [i for i in range(n) if i not in self._dead]
                ready = {i: max(self._cool.get(i, 0.0), self._pace_until(i, now, est)) for i in live}
                if live and all(r > now for r in ready.values()):  # no key is usable: wait for the soonest
                    soonest = min(live, key=ready.get)
                    wait = ready[soonest] - now
                    if now - start + wait <= min(self.max_retry_wait_s, deadline_s):
                        self.sleep(wait)
                        self.waited_s += wait
                        self._pace.pop(soonest, None)  # the sleep covered it (also under a frozen test clock)
                        self._cool.pop(soonest, None)
                        continue
                if not live:  # all dead: let the provider's own auth error through
                    k = self._rr % n
                    self._dead.discard(k)
                elif limited:  # waiting would bust the budget: a request now is sure to 429, so let the fallback run
                    raise LLMUnavailable(
                        f"every key is rate limited for another {min(ready.values()) - now:.0f}s, past the wait budget",
                        quota=True,
                    )
                else:  # only header pacing says so (no 429 yet): send on the soonest key
                    k = min(live, key=ready.get)
            idx = k if k is not None else 0
            key = keys[idx]
            headers = {"Authorization": f"Bearer {key}"} if key else {}
            left = min(self.timeout, deadline_s - (now - start))
            try:
                resp = self._post(client, body, headers, left, start + deadline_s)
            except (httpx.ConnectTimeout, httpx.RemoteProtocolError):
                # every address was slow, or the kept connection had been closed: once more, patiently
                left = min(self.timeout, start + deadline_s - self.clock())
                if left <= 0:
                    raise
                resp = self._post(client, body, headers, left, start + deadline_s, connect_s=_SLOW_CONNECT_S)
            self._note_limits(idx, resp, self.clock())
            if resp.status_code in (401, 403) and self.keys:
                self._dead.add(idx)
                if len(self._dead) < n:
                    continue
                return resp
            if resp.status_code not in _RETRY_STATUS:
                return resp
            limited = True
            wait = min(_BACKOFF_CAP, _BACKOFF_START * 2 ** min(attempt, 6))
            hint = None
            try:
                try:
                    hinted = float(resp.headers["retry-after"])
                except (KeyError, ValueError):  # absent, or an HTTP-date: try the body's retryDelay
                    hinted = _body_retry_delay(resp)
                if math.isfinite(hinted) and hinted >= 0:
                    wait = max(hinted, _MIN_WAIT)
                    hint = hinted
            except (KeyError, ValueError):
                pass
            now = self.clock()
            self._cool[idx] = now + wait
            if self.keys and any(
                i not in self._dead and self._cool.get(i, 0.0) <= now and self._pace_until(i, now, est) <= now
                for i in range(n)
            ):
                continue  # another key is free: no sleep, no retry counted
            kind = _limit_kind(resp)
            if "per day" in kind:  # waiting cannot help within this run: fail now (the fallback takes over)
                raise LLMUnavailable(
                    f"rate limited: HTTP {resp.status_code}{kind}; daily limit"
                    + (f", retry-after {hint:g}s" if hint is not None else ""),
                    retry_after_s=hint,
                    quota=True,
                )
            live = [i for i in range(n) if i not in self._dead] or [idx]
            soonest = min(live, key=lambda i: self._cool.get(i, 0.0))
            wait = max(self._cool.get(soonest, 0.0) - now, _MIN_WAIT)
            if hint is not None:
                hint = wait
            elapsed = now - start
            if attempt < self.max_retry_attempts and hint is not None and (
                elapsed + wait > self.max_retry_wait_s
            ):
                raise LLMUnavailable(
                    f"rate limited: HTTP {resp.status_code}{_limit_kind(resp)}; retry-after {hint:g}s exceeds the "
                    f"{self.max_retry_wait_s:g}s wait budget (provider quota?)",
                    retry_after_s=hint,
                    quota=True,
                )
            if attempt >= self.max_retry_attempts or elapsed + wait > self.max_retry_wait_s:
                raise LLMUnavailable(
                    f"rate limited: HTTP {resp.status_code}{_limit_kind(resp)} still returned after "
                    f"{attempt} retries and {elapsed:.0f}s",
                    quota=True,
                )
            if elapsed + wait > deadline_s:
                raise LLMUnavailable(
                    f"rate limited: HTTP {resp.status_code}; the next wait of {wait:g}s would pass "
                    f"the {deadline_s:g}s call deadline",
                    quota=True,
                )
            self.sleep(wait)
            self.waited_s += wait
            self._cool[soonest] = 0.0  # the sleep covered it (also under a frozen test clock)
            attempt += 1

    def _post(
        self, client: httpx.Client, body: dict, headers: dict, timeout: float, deadline_at: float,
        connect_s: float = CONNECT_S,
    ) -> httpx.Response:
        """POST, reading the body in chunks so ``deadline_at`` (on ``self.clock``) is a hard cap:
        httpx's timeout is per read, so a body trickling in byte by byte would never trip it."""
        with client.stream(
            "POST", f"{self.base_url}/chat/completions", json=body, headers=headers,
            timeout=httpx.Timeout(max(timeout, 0.001), connect=max(min(timeout, connect_s), 0.001)),
        ) as r:
            # watchdog: a read that stalls mid-body would outlast the deadline, so close the response at it
            fired = threading.Event()  # the timer can fire a tick before self.clock() reaches the deadline
            # a read timeout derived from the remaining deadline is the deadline itself, a tick early
            capped = timeout >= deadline_at - self.clock() - 0.05

            def expire() -> None:
                fired.set()
                r.close()

            dog = threading.Timer(min(max(deadline_at - self.clock(), 0.0), 86400.0), expire)
            dog.daemon = True
            dog.start()
            chunks = []
            try:
                for chunk in r.iter_bytes():
                    if self.clock() >= deadline_at:
                        raise LLMUnavailable("no answer within the call deadline (response too slow)")
                    chunks.append(chunk)
            except (httpx.HTTPError, httpx.StreamError) as e:  # closed under us by the watchdog
                if fired.is_set() or self.clock() >= deadline_at or (capped and isinstance(e, httpx.TimeoutException)):
                    raise LLMUnavailable("no answer within the call deadline (response too slow)") from e
                raise
            finally:
                dog.cancel()
            # iter_bytes already gunzipped: drop Content-Encoding/-Length or Response decodes again
            hdrs = [(k, v) for k, v in r.headers.multi_items() if k.lower() not in ("content-encoding", "content-length")]
            return httpx.Response(r.status_code, headers=hdrs, content=b"".join(chunks), request=r.request)

    def complete(
        self, messages: list[dict], schema: dict, temperature: float, deadline_s: float | None = None
    ) -> RawCompletion:
        body = {
            "model": self.model,
            "messages": messages,
            "temperature": temperature,
            "response_format": {
                "type": "json_schema",
                "json_schema": {"name": "out", "schema": schema},
            },
        }
        if self.send_seed:
            body["seed"] = 0
        if self.reasoning_effort:  # only when set, so unset requests stay byte-identical
            body["reasoning_effort"] = self.reasoning_effort
        try:
            resp = self._post_with_backoff(self._http(), body, deadline_s)
            if not resp.is_success:
                failed = _failed_generation(resp)
                if failed is not None:  # the repair loop validates it and asks again
                    return RawCompletion(failed, None, None, _provider_error(resp).get("code"))
                if resp.status_code == 400 and _TOOL_FAILED in resp.text:
                    # the model emitted a tool call though none was offered: its output, not an outage
                    return RawCompletion("", None, None, _TOOL_FAILED)
                raise LLMUnavailable(
                    f"provider returned HTTP {resp.status_code}{_error_detail(resp)}",
                    # 413: the request is over this provider's size or per-minute limit; a
                    # fallback with other limits may take it, so it counts as a quota failure
                    quota=resp.status_code == 413,
                )
            data = resp.json()
            text = data["choices"][0]["message"]["content"]
            if not isinstance(text, str):
                raise LLMUnavailable("empty model content")
        except LLMUnavailable:
            raise
        except httpx.HTTPError as e:
            raise LLMUnavailable(f"provider request failed: {type(e).__name__}") from e
        except (ValueError, KeyError, IndexError, TypeError) as e:
            raise LLMUnavailable(f"malformed provider response: {type(e).__name__}") from e
        usage = data.get("usage") or {}
        return RawCompletion(text, usage.get("prompt_tokens"), usage.get("completion_tokens"))


_TOOL_FAILED = "tool_use_failed"


def _provider_error(resp: httpx.Response) -> dict:
    try:
        body = resp.json()
        if isinstance(body, list) and body:  # Gemini wraps the error object in a list
            body = body[0]
        err = body.get("error")
    except (ValueError, AttributeError):
        return {}
    return err if isinstance(err, dict) else {}


_LIMIT = re.compile(r"\b(tokens|requests) per (second|minute|hour|day)\b", re.IGNORECASE)


def _limit_kind(resp: httpx.Response) -> str:
    """Which quota a 429 hit (e.g. " (tokens per day)"), from the provider's message; a daily
    limit is why every key can need more than the wait budget."""
    err = _provider_error(resp)
    m = _LIMIT.search(str(err.get("message", "")))
    if m:
        return f" ({m.group(0).lower()})"
    for d in _details(err):  # Gemini: QuotaFailure.violations[].quotaId, e.g. ...RequestsPerDay...
        for v in d.get("violations") or []:
            q = _QUOTA_ID.search(str(v.get("quotaId", ""))) if isinstance(v, dict) else None
            if q:
                return f" ({q.group(1).lower()} per {q.group(2).lower()})"
    return ""


_QUOTA_ID = re.compile(r"(Requests|Tokens)Per(Second|Minute|Hour|Day)")


def _details(err: dict) -> list[dict]:
    d = err.get("details")
    return [x for x in d if isinstance(x, dict)] if isinstance(d, list) else []


def _body_retry_delay(resp: httpx.Response) -> float:
    """Gemini's 429 has no retry-after header: RetryInfo.retryDelay (e.g. "37s") in the body."""
    for d in _details(_provider_error(resp)):
        if str(d.get("@type", "")).endswith("RetryInfo"):
            return float(str(d.get("retryDelay", "")).removesuffix("s"))
    raise KeyError("retry-after")


def _failed_generation(resp: httpx.Response) -> str | None:
    """Groq answers HTTP 400 ``json_validate_failed`` when the model's JSON misses the
    schema, with the model's text in ``error.failed_generation``. That is invalid model
    output (repairable), not an unavailable provider (first live run of A3c/B-missing-docs)."""
    err = _provider_error(resp)
    text = err.get("failed_generation")
    if (
        resp.status_code == 400
        and err.get("code") == "json_validate_failed"
        and isinstance(text, str)
    ):
        return text
    return None


def _error_detail(resp: httpx.Response) -> str:
    """The provider's error code and message (never the request), so a failure says why."""
    err = _provider_error(resp)
    detail = " ".join(str(err[k]) for k in ("code", "message") if err.get(k))
    return f": {detail[:200]}" if detail else ""


class FakeProvider:
    """Deterministic provider for tests: `responder(messages)` returns the raw text."""

    name = "fake"

    def __init__(self, responder: Callable[[list[dict]], str], model: str = "fake"):
        self.responder = responder
        self.model = model

    def complete(self, messages: list[dict], schema: dict, temperature: float) -> RawCompletion:
        return RawCompletion(self.responder(messages), None, None)


def read_keys(var: str) -> list[str]:
    """Keys from ``$<var>S`` (comma-separated, e.g. GROQ_API_KEYS) then ``$<var>``, deduped."""
    raw = [*os.environ.get(var + "S", "").split(","), os.environ.get(var, "")]
    return list(dict.fromkeys(k.strip() for k in raw if k.strip()))


def _has_fallback(cfg: ProviderConfig) -> bool:
    fb = cfg.fallback
    return fb is not None and (not fb.api_key_env or bool(read_keys(fb.api_key_env)))


def make_provider(
    cfg: ProviderConfig, responder: Callable[[list[dict]], str] | None = None
) -> LLMProvider:
    if cfg.kind == "fake":
        if responder is None:
            raise ValueError("kind 'fake' requires a responder")
        return FakeProvider(responder, model=cfg.model)
    return OpenAICompatProvider(
        cfg.base_url,
        cfg.model,
        read_keys(cfg.api_key_env) if cfg.api_key_env else None,
        reasoning_effort=cfg.reasoning_effort,
        send_seed=cfg.send_seed,
        max_retry_wait_s=min(cfg.max_retry_wait_s, _WAIT_WITH_FALLBACK_S) if _has_fallback(cfg) else cfg.max_retry_wait_s,
        max_retry_attempts=cfg.max_retry_attempts,
        deadline_s=cfg.call_deadline_s,
    )


_warned: set[str] = set()


def make_fallback(cfg: ProviderConfig, need_key: bool = True) -> LLMProvider | None:
    """The profile's fallback provider, or None (say so once, on stderr) if it has none or its
    key variable is unset. Replay passes ``need_key=False``: it only reads the cassette."""
    fb = cfg.fallback
    if fb is None:
        return None
    if need_key and fb.api_key_env and not read_keys(fb.api_key_env):
        if fb.api_key_env not in _warned:
            _warned.add(fb.api_key_env)
            print(f"no fallback for {cfg.model}: {fb.api_key_env} is not set", file=sys.stderr)
        return None
    return make_provider(fb)


@dataclass(frozen=True)
class CallRecord:
    role: str
    provider: str
    model: str
    input_tokens: int | None
    output_tokens: int | None
    latency_ms: float
    cost_usd: float | None
    cassette_hit: bool
    repairs: int = 0
    provider_errors: list[str] = field(default_factory=list)


_THINK = re.compile(r"^<think>.*?</think>", re.DOTALL)
_FENCE = re.compile(r"^```(?:json)?\s*(.*?)\s*```$", re.DOTALL)


def _clean(text: str) -> str:
    text = text.strip()
    text = _THINK.sub("", text).strip()
    m = _FENCE.match(text)
    if m:
        text = m.group(1).strip()
    return text


def _debug_log(rc: RawCompletion, errors: str) -> None:
    """Append one rejected attempt to $KEYSTONE_LLM_DEBUG_DIR/llm_debug.jsonl (off by default).
    Holds the model text, validation errors and provider code; never keys or headers."""
    d = os.environ.get("KEYSTONE_LLM_DEBUG_DIR")
    if not d:
        return
    row = {"failed_generation": rc.text, "errors": errors, "provider_error": rc.provider_error}
    path = Path(d)
    path.mkdir(parents=True, exist_ok=True)
    with (path / "llm_debug.jsonl").open("a", encoding="utf-8") as f:
        f.write(json.dumps(row) + "\n")


def _sum(values: list[int | None]) -> int | None:
    return None if any(v is None for v in values) else sum(values)  # type: ignore[arg-type]


class Gateway:
    def __init__(
        self,
        provider: LLMProvider,
        mode: Literal["live", "record", "replay"],
        cassette: Cassette | None,
        pricing: dict[str, Price],
        fallback: LLMProvider | None = None,
    ):
        if mode in ("record", "replay") and cassette is None:
            raise ValueError(f"mode {mode!r} requires a cassette")
        self.provider = provider
        self.mode = mode
        self.cassette = cassette
        self.pricing = pricing
        self.fallback = fallback  # tried once for a call the primary refuses on quota

    def _attempt(
        self, messages: list[dict], schema: dict, deadline_at: float | None = None, sticky: bool = False
    ) -> tuple[RawCompletion, float, bool, float | None, LLMProvider]:
        """One provider round, on the fallback if the primary hit its quota (replay: if only the
        fallback's recording has it). ``sticky``: go straight to the fallback (it already answered
        this call). Returns (completion, latency_ms, cassette_hit, cost_usd, provider)."""
        if sticky and self.fallback is not None:
            return self._run(self.fallback, messages, schema, deadline_at)
        try:
            return self._run(self.provider, messages, schema, deadline_at)
        except ReplayMiss as miss:
            if self.fallback is None or self.mode != "replay":
                raise
            primary_miss = miss
        except LLMUnavailable as e:
            if self.fallback is None or not e.quota or self.mode == "replay":
                raise
            primary_miss = None
        try:
            return self._run(self.fallback, messages, schema, deadline_at)
        except ReplayMiss:
            if primary_miss is not None:
                raise primary_miss from None  # name the primary model, not the replay fallback
            raise

    def _run(
        self, provider: LLMProvider, messages: list[dict], schema: dict, deadline_at: float | None
    ) -> tuple[RawCompletion, float, bool, float | None, LLMProvider]:
        completion: RawCompletion | None = None
        latency_ms = 0.0
        hit = False
        key = None
        if self.mode != "live":
            assert self.cassette is not None
            key = self.cassette.key(
                provider.name, provider.model, messages, schema, PARAMS
            )
            entry = self.cassette.get_entry(key)
            if entry is not None:
                completion = RawCompletion(
                    entry["text"], entry["input_tokens"], entry["output_tokens"], entry.get("provider_error")
                )
                latency_ms = float(entry["latency_ms"])
                hit = True
            elif self.mode == "replay":
                raise ReplayMiss(
                    f"{provider.model}: no recording for this scenario (request {key[:12]}); "
                    "use --fake (test-only) or record with --mode record"
                )
        if completion is None:
            start = time.perf_counter()
            kw = {}
            if deadline_at is not None:  # one deadline for the whole complete_json, repairs included
                # clamp: (now + d) - later_now can round a ulp above d
                kw["deadline_s"] = min(deadline_at - time.monotonic(), getattr(provider, "deadline_s", float("inf")))
                if kw["deadline_s"] <= 0:
                    raise LLMUnavailable("no answer within the call deadline (repairs included)")
            waited = getattr(provider, "waited_s", 0.0)
            completion = provider.complete(messages, schema, PARAMS["temperature"], **kw)
            # model time only: rate-limit sleeps (free tier) are queueing, not response time
            slept = getattr(provider, "waited_s", 0.0) - waited
            latency_ms = max(0.0, (time.perf_counter() - start - slept) * 1000)
            if self.mode == "record":
                assert self.cassette is not None and key is not None
                self.cassette.put(key, completion, latency_ms)
        return completion, latency_ms, hit, self._cost(completion, provider), provider

    def _cost(self, rc: RawCompletion, provider: LLMProvider) -> float | None:
        price = self.pricing.get(provider.model)
        if price is None or rc.input_tokens is None or rc.output_tokens is None:
            return None
        return (
            rc.input_tokens * price.input_per_mtok + rc.output_tokens * price.output_per_mtok
        ) / 1e6

    def complete_json(
        self, role: str, messages: list[dict], schema_model: type[T], max_repairs: int = 2
    ) -> tuple[T, CallRecord]:
        if max_repairs < 0:
            raise ValueError("max_repairs must be >= 0")
        schema = schema_model.model_json_schema()
        convo = list(messages)
        completions: list[RawCompletion] = []
        latencies: list[float] = []
        hits: list[bool] = []
        costs: list[float | None] = []
        last_text, errors = "", ""
        d = getattr(self.provider, "deadline_s", None)
        deadline_at = None if d is None else time.monotonic() + d

        def make_record(used: LLMProvider) -> CallRecord:
            return CallRecord(
                role=role,
                provider=used.name,
                model=used.model,
                input_tokens=_sum([c.input_tokens for c in completions]),
                output_tokens=_sum([c.output_tokens for c in completions]),
                latency_ms=sum(latencies),
                cost_usd=None if any(c is None for c in costs) else sum(costs),  # type: ignore[arg-type]
                cassette_hit=all(hits),
                repairs=len(completions) - 1,
                provider_errors=[c.provider_error for c in completions if c.provider_error],
            )

        on_fallback = False  # once the fallback answered, repairs stay there (the primary may be in backoff)
        for _ in range(max_repairs + 1):
            try:
                rc, latency, hit, cost, used = self._attempt(convo, schema, deadline_at, on_fallback)
                on_fallback = used is self.fallback and self.fallback is not None
            except LLMUnavailable as e:
                if completions and deadline_at is not None and time.monotonic() >= deadline_at:
                    # slow, invalid output: the model answered, so it is invalid, not unavailable
                    raise LLMOutputInvalid(last_text, errors, make_record(self.provider)) from e
                raise
            completions.append(rc)
            latencies.append(latency)
            hits.append(hit)
            costs.append(cost)
            last_text = rc.text
            if rc.provider_error == _TOOL_FAILED:  # no text to validate; replay stores the same marker
                errors = "the provider rejected a tool call (tool_use_failed)"
                convo = convo + [
                    {"role": "user", "content": "Answer with one JSON object only; there are no tools to call."}
                ]
                continue
            try:
                parsed = schema_model.model_validate_json(_clean(rc.text))
            except ValidationError as e:
                errors = "; ".join(
                    f"{'.'.join(map(str, d['loc'])) or '<root>'}: {d['msg']}" for d in e.errors()
                )
                _debug_log(rc, errors)
            else:
                record = make_record(used)
                return parsed, record
            convo = convo + [
                {"role": "assistant", "content": rc.text},
                {
                    "role": "user",
                    "content": f"Your output did not match the schema: {errors}. "
                    "Return only JSON matching the schema.",
                },
            ]
        raise LLMOutputInvalid(last_text, errors, make_record(self.fallback if on_fallback and self.fallback else self.provider))
