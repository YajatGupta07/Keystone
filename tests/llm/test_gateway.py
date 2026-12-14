import json
from pathlib import Path

import httpx
import pytest
from pydantic import BaseModel

from keystone_agent.config import Price, ProviderConfig
from keystone_agent.llm.cassette import Cassette
from keystone_agent.llm.gateway import (
    FakeProvider,
    Gateway,
    LLMOutputInvalid,
    LLMUnavailable,
    OpenAICompatProvider,
    RawCompletion,
    ReplayMiss,
    make_provider,
)


class Out(BaseModel):
    n: int


MSGS = [{"role": "user", "content": "give n"}]


class Scripted:
    """Provider returning scripted RawCompletions and counting calls."""

    name = "scripted"
    model = "m1"

    def __init__(self, *texts: str, tokens=(10, 5)):
        self.texts = list(texts)
        self.calls: list[list[dict]] = []
        self.tokens = tokens

    def complete(self, messages, schema, temperature, deadline_s=None):
        self.calls.append(messages)
        return RawCompletion(self.texts.pop(0), *self.tokens)


def test_openai_compat_request_shape():
    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["path"] = request.url.path
        seen["auth"] = request.headers.get("authorization")
        seen["body"] = json.loads(request.content)
        return httpx.Response(
            200,
            json={
                "choices": [{"message": {"content": '{"n": 1}'}}],
                "usage": {"prompt_tokens": 7, "completion_tokens": 2},
            },
        )

    p = OpenAICompatProvider(
        "http://x.test/v1", "mm", "sekret", transport=httpx.MockTransport(handler)
    )
    schema = Out.model_json_schema()
    rc = p.complete(MSGS, schema, 0.0)
    assert seen["path"] == "/v1/chat/completions"
    assert seen["auth"] == "Bearer sekret"
    b = seen["body"]
    assert b["model"] == "mm" and b["temperature"] == 0.0 and b["seed"] == 0
    assert b["response_format"] == {
        "type": "json_schema",
        "json_schema": {"name": "out", "schema": schema},
    }
    assert rc == RawCompletion('{"n": 1}', 7, 2)


def test_openai_compat_no_key_no_auth_header_and_missing_usage():
    seen = {}

    def handler(request):
        seen["auth"] = request.headers.get("authorization")
        return httpx.Response(200, json={"choices": [{"message": {"content": "{}"}}]})

    p = OpenAICompatProvider("http://x.test/v1/", "m", None, transport=httpx.MockTransport(handler))
    rc = p.complete(MSGS, {}, 0.0)
    assert seen["auth"] is None
    assert rc.input_tokens is None and rc.output_tokens is None


def test_openai_compat_errors_become_unavailable_without_key():
    p = OpenAICompatProvider(
        "http://x.test/v1",
        "m",
        "topsecret",
        transport=httpx.MockTransport(lambda r: httpx.Response(500, text="down")),
    )
    with pytest.raises(LLMUnavailable) as e:
        p.complete(MSGS, {}, 0.0)
    assert "500" in str(e.value) and "topsecret" not in str(e.value)

    def boom(request):
        raise httpx.ConnectError("refused")

    p2 = OpenAICompatProvider("http://x.test/v1", "m", None, transport=httpx.MockTransport(boom))
    with pytest.raises(LLMUnavailable):
        p2.complete(MSGS, {}, 0.0)


def test_make_provider(monkeypatch):
    monkeypatch.setenv("K_ENV", "abc")
    cfg = ProviderConfig(
        kind="openai_compat", base_url="http://x/v1", model="m", api_key_env="K_ENV"
    )
    p = make_provider(cfg)
    assert isinstance(p, OpenAICompatProvider) and p.api_key == "abc"
    monkeypatch.delenv("K_ENV")
    assert make_provider(cfg).api_key is None
    fake_cfg = ProviderConfig(kind="fake", base_url="", model="fm")
    with pytest.raises(ValueError):
        make_provider(fake_cfg)
    fp = make_provider(fake_cfg, responder=lambda m: '{"n": 1}')
    assert isinstance(fp, FakeProvider) and fp.model == "fm"


def test_gateway_validates_into_model():
    prov = Scripted('{"n": 4}')
    out, rec = Gateway(prov, "live", None, {}).complete_json("planner", MSGS, Out)
    assert out == Out(n=4)
    assert rec.role == "planner" and rec.provider == "scripted" and rec.model == "m1"
    assert (rec.input_tokens, rec.output_tokens) == (10, 5)
    assert rec.cassette_hit is False


def test_gateway_cleans_think_and_fence():
    prov = Scripted('  <think>hmm\n{"n": 0}</think>\n```json\n{"n": 9}\n```  ')
    out, _ = Gateway(prov, "live", None, {}).complete_json("r", MSGS, Out)
    assert out.n == 9
    assert len(prov.calls) == 1


def test_gateway_repairs_once_then_succeeds():
    prov = Scripted("not json", '{"n": 2}')
    out, rec = Gateway(prov, "live", None, {}).complete_json("r", MSGS, Out)
    assert out.n == 2
    assert len(prov.calls) == 2
    repair = prov.calls[1]
    assert repair[:1] == MSGS
    assert repair[1] == {"role": "assistant", "content": "not json"}
    assert repair[2]["role"] == "user"
    assert repair[2]["content"].startswith("Your output did not match the schema: ")
    assert repair[2]["content"].endswith(". Return only JSON matching the schema.")
    assert (rec.input_tokens, rec.output_tokens) == (20, 10)  # summed over attempts


def test_gateway_repairs_on_validation_error():
    prov = Scripted('{"n": "x"}', '{"n": 3}')
    out, _ = Gateway(prov, "live", None, {}).complete_json("r", MSGS, Out)
    assert out.n == 3


def test_gateway_raises_after_two_repairs():
    prov = Scripted("bad1", "bad2", "bad3", "never")
    with pytest.raises(LLMOutputInvalid) as e:
        Gateway(prov, "live", None, {}).complete_json("r", MSGS, Out)
    assert len(prov.calls) == 3
    assert e.value.last_text == "bad3"
    assert e.value.errors


def test_modes_require_cassette():
    for mode in ("record", "replay"):
        with pytest.raises(ValueError):
            Gateway(Scripted(), mode, None, {})


def test_record_then_replay_identical_without_provider_calls(tmp_path: Path):
    path = tmp_path / "c.jsonl"
    rec_prov = Scripted("garbage", '{"n": 5}')
    g1 = Gateway(rec_prov, "record", Cassette(path), {})
    out1, r1 = g1.complete_json("r", MSGS, Out)
    assert r1.cassette_hit is False and len(rec_prov.calls) == 2

    replay_prov = Scripted()  # would IndexError if called
    g2 = Gateway(replay_prov, "replay", Cassette(path), {})
    out2, r2 = g2.complete_json("r", MSGS, Out)
    assert out2 == out1
    assert replay_prov.calls == []
    assert r2.cassette_hit is True
    assert (r2.input_tokens, r2.output_tokens) == (r1.input_tokens, r1.output_tokens)
    assert r2.latency_ms == pytest.approx(r1.latency_ms)

    # record mode hits the cassette too
    out3, r3 = Gateway(Scripted(), "record", Cassette(path), {}).complete_json("r", MSGS, Out)
    assert out3 == out1 and r3.cassette_hit is True


def test_live_ignores_cassette(tmp_path: Path):
    path = tmp_path / "c.jsonl"
    c = Cassette(path)
    Gateway(Scripted('{"n": 1}'), "record", c, {}).complete_json("r", MSGS, Out)
    prov = Scripted('{"n": 2}')
    out, rec = Gateway(prov, "live", c, {}).complete_json("r", MSGS, Out)
    assert out.n == 2 and rec.cassette_hit is False and len(prov.calls) == 1


def test_replay_miss_raises(tmp_path: Path):
    g = Gateway(Scripted(), "replay", Cassette(tmp_path / "c.jsonl"), {})
    with pytest.raises(ReplayMiss):
        g.complete_json("r", MSGS, Out)
    assert issubclass(ReplayMiss, LLMUnavailable)


def test_cost_null_when_unpriced():
    _, rec = Gateway(Scripted('{"n": 1}'), "live", None, {}).complete_json("r", MSGS, Out)
    assert rec.cost_usd is None


def test_cost_null_when_tokens_unknown():
    prov = Scripted('{"n": 1}', tokens=(None, None))
    pricing = {"m1": Price(input_per_mtok=1.0, output_per_mtok=2.0, source="test")}
    _, rec = Gateway(prov, "live", None, pricing).complete_json("r", MSGS, Out)
    assert rec.cost_usd is None and rec.input_tokens is None


def test_cost_computed_when_priced():
    prov = Scripted("bad", '{"n": 1}', tokens=(1_000_000, 500_000))
    pricing = {"m1": Price(input_per_mtok=2.0, output_per_mtok=4.0, source="test")}
    _, rec = Gateway(prov, "live", None, pricing).complete_json("r", MSGS, Out)
    # two attempts, each 1M in / 0.5M out -> 2*2 + 1*4 = 8
    assert rec.cost_usd == pytest.approx(8.0)


def test_fake_provider():
    p = FakeProvider(lambda m: '{"n": 1}')
    assert p.name == "fake" and p.model == "fake"
    assert p.complete(MSGS, {}, 0.0).text == '{"n": 1}'


@pytest.mark.parametrize("content", [None, 42, ["x"]])
def test_openai_compat_non_string_content_is_unavailable(content):
    transport = httpx.MockTransport(
        lambda r: httpx.Response(200, json={"choices": [{"message": {"content": content}}]})
    )
    p = OpenAICompatProvider("http://x.test/v1", "m", None, transport=transport)
    with pytest.raises(LLMUnavailable, match="empty model content"):
        p.complete(MSGS, {}, 0.0)


def test_gateway_negative_max_repairs_is_a_value_error():
    prov = Scripted('{"n": 1}')
    with pytest.raises(ValueError, match="max_repairs"):
        Gateway(prov, "live", None, {}).complete_json("r", MSGS, Out, max_repairs=-1)
    assert prov.calls == []


class FakeTime:
    """Injectable sleep + monotonic clock: sleeping advances the clock, nothing really waits."""

    def __init__(self, per_request: float = 0.0):
        self.now, self.per_request, self.sleeps = 0.0, per_request, []

    def sleep(self, seconds: float) -> None:
        self.sleeps.append(seconds)
        self.now += seconds

    def clock(self) -> float:
        return self.now


def _retrying(responses, sleeps, budget=300, key="topsecret", attempts=20, per_request=0.0):
    """A provider whose transport answers from `responses` (one per call, the last repeating)
    and whose sleeps are recorded into `sleeps` instead of happening."""
    calls = []
    ft = FakeTime()

    def handler(request):
        calls.append(request)
        ft.now += per_request
        return responses[min(len(calls), len(responses)) - 1]

    def sleep(seconds):
        ft.sleep(seconds)
        sleeps.append(seconds)

    p = OpenAICompatProvider(
        "http://x.test/v1", "m", key, transport=httpx.MockTransport(handler),
        max_retry_wait_s=budget, sleep=sleep, clock=ft.clock, max_retry_attempts=attempts,
        deadline_s=10**9,
    )  # fmt: skip
    return p, calls


OK = httpx.Response(200, json={"choices": [{"message": {"content": "{}"}}]})


def test_429_with_retry_after_waits_that_long_then_succeeds():
    sleeps: list[float] = []
    p, calls = _retrying([httpx.Response(429, headers={"retry-after": "7"}), OK], sleeps)
    assert p.complete(MSGS, {}, 0.0).text == "{}"
    assert sleeps == [7.0] and len(calls) == 2


def test_503_without_retry_after_backs_off_exponentially_with_cap():
    sleeps: list[float] = []
    busy = httpx.Response(503)
    p, _calls = _retrying([busy] * 8 + [OK], sleeps, budget=10_000)
    p.complete(MSGS, {}, 0.0)
    assert sleeps == [2, 4, 8, 16, 32, 60, 60, 60]


def test_repeated_429_gives_up_after_the_budget():
    sleeps: list[float] = []
    p, calls = _retrying([httpx.Response(429)], sleeps, budget=10)
    with pytest.raises(LLMUnavailable, match="rate limited") as e:
        p.complete(MSGS, {}, 0.0)
    assert sleeps == [2, 4]  # the next wait (8 s) would pass the 10 s budget
    assert len(calls) == 3
    assert "topsecret" not in str(e.value)


def test_retry_after_longer_than_budget_gives_up_at_once():
    sleeps: list[float] = []
    p, calls = _retrying([httpx.Response(429, headers={"retry-after": "500"})], sleeps)
    with pytest.raises(LLMUnavailable, match="rate limited"):
        p.complete(MSGS, {}, 0.0)
    assert sleeps == [] and len(calls) == 1


def test_retry_after_over_budget_is_named_in_the_error():
    """R59: the error says the server's retry-after was the reason, not just 'rate limited'."""
    sleeps: list[float] = []
    p, _calls = _retrying([httpx.Response(429, headers={"retry-after": "3600"})], sleeps)
    with pytest.raises(LLMUnavailable) as e:
        p.complete(MSGS, {}, 0.0)
    assert str(e.value) == (
        "rate limited: HTTP 429; retry-after 3600s exceeds the 300s wait budget (provider quota?)"
    )


def test_400_is_not_retried():
    sleeps: list[float] = []
    p, calls = _retrying([httpx.Response(400, text="bad request")], sleeps)
    with pytest.raises(LLMUnavailable, match="400"):
        p.complete(MSGS, {}, 0.0)
    assert sleeps == [] and len(calls) == 1


def test_make_provider_passes_retry_budget(monkeypatch):
    cfg = ProviderConfig(kind="openai_compat", base_url="http://x", model="m", max_retry_wait_s=42)
    assert make_provider(cfg).max_retry_wait_s == 42


def test_retry_after_zero_is_floored_and_attempts_are_capped():
    sleeps: list[float] = []
    p, calls = _retrying([httpx.Response(429, headers={"retry-after": "0"})], sleeps, attempts=5)
    with pytest.raises(LLMUnavailable, match="rate limited.*5 retries"):
        p.complete(MSGS, {}, 0.0)
    assert sleeps == [1.0] * 5 and len(calls) == 6


def test_default_attempt_cap_bounds_endless_429s_without_overflow():
    sleeps: list[float] = []
    p, calls = _retrying([httpx.Response(429)], sleeps, budget=10**9)
    with pytest.raises(LLMUnavailable, match="rate limited"):
        p.complete(MSGS, {}, 0.0)
    assert len(calls) == 21 and len(sleeps) == 20
    assert sleeps[:8] == [2, 4, 8, 16, 32, 60, 60, 60] and max(sleeps) == 60


def test_budget_counts_request_time_not_only_sleeps():
    sleeps: list[float] = []
    # every request takes 4 s; waits are 2, 4, 8: the third wait would end at 18+8 > 15, and
    # sleeps alone (2+4+8 = 14) would have fit the budget
    p, calls = _retrying([httpx.Response(429)], sleeps, budget=15, per_request=4.0)
    with pytest.raises(LLMUnavailable, match="rate limited"):
        p.complete(MSGS, {}, 0.0)
    assert sleeps == [2, 4] and len(calls) == 3


def test_nan_and_garbage_retry_after_fall_back_to_backoff():
    for bad in ("nan", "soon", "-3"):
        sleeps: list[float] = []
        p, _ = _retrying([httpx.Response(429, headers={"retry-after": bad}), OK], sleeps)
        p.complete(MSGS, {}, 0.0)
        assert sleeps == [2.0]


def test_groq_json_validate_failed_goes_to_the_repair_loop():
    """Live-run fix: Groq's 400 json_validate_failed is invalid model output, not an outage."""
    bad = {
        "error": {
            "code": "json_validate_failed",
            "message": "Failed to validate JSON",
            "failed_generation": '{"actions": "oops"}',
        }
    }
    p = OpenAICompatProvider(
        "http://x.test/v1",
        "m",
        None,
        transport=httpx.MockTransport(lambda r: httpx.Response(400, json=bad)),
    )
    assert p.complete([{"role": "user", "content": "x"}], {}, 0).text == '{"actions": "oops"}'


def test_other_http_400_says_why():
    err = {"error": {"code": "context_length_exceeded", "message": "too long"}}
    p = OpenAICompatProvider(
        "http://x.test/v1",
        "m",
        None,
        transport=httpx.MockTransport(lambda r: httpx.Response(400, json=err)),
    )
    with pytest.raises(LLMUnavailable, match="HTTP 400: context_length_exceeded too long"):
        p.complete([{"role": "user", "content": "x"}], {}, 0)


def _groq_400_then_ok():
    bad = {
        "error": {
            "code": "json_validate_failed",
            "message": "Failed to validate JSON",
            "failed_generation": '{"n": "oops"}',
        }
    }
    replies = [
        httpx.Response(400, json=bad),
        httpx.Response(200, json={"choices": [{"message": {"content": '{"n": 3}'}}]}),
    ]
    p = OpenAICompatProvider(
        "http://x.test/v1",
        "m",
        "sk-secret-key",
        transport=httpx.MockTransport(lambda r: replies.pop(0)),
    )
    return Gateway(p, "live", None, {})


def test_call_record_counts_repairs_and_provider_errors(monkeypatch):
    monkeypatch.delenv("KEYSTONE_LLM_DEBUG_DIR", raising=False)
    out, rec = _groq_400_then_ok().complete_json("decide", MSGS, Out)
    assert out.n == 3 and rec.repairs == 1 and rec.provider_errors == ["json_validate_failed"]


def test_debug_file_only_when_env_set_and_never_has_the_key(monkeypatch, tmp_path):
    monkeypatch.delenv("KEYSTONE_LLM_DEBUG_DIR", raising=False)
    _groq_400_then_ok().complete_json("decide", MSGS, Out)
    assert not list(tmp_path.iterdir())
    monkeypatch.setenv("KEYSTONE_LLM_DEBUG_DIR", str(tmp_path))
    _groq_400_then_ok().complete_json("decide", MSGS, Out)
    text = (tmp_path / "llm_debug.jsonl").read_text(encoding="utf-8")
    line = json.loads(text.splitlines()[0])
    assert line["provider_error"] == "json_validate_failed"
    assert line["failed_generation"] == '{"n": "oops"}' and line["errors"]
    assert "sk-secret-key" not in text and "Bearer" not in text


def test_clean_call_has_zero_repairs():
    prov = Scripted('{"n": 1}')
    _, rec = Gateway(prov, "live", None, {}).complete_json("t", MSGS, Out)
    assert rec.repairs == 0 and rec.provider_errors == []


# --- R73: per-call key rotation and reasoning effort ---


def _rotating(handler_map, keys, budget=300):
    """Provider over `keys`; handler_map(key, n) -> response, n = this key's call count."""
    ft, sleeps, seen, count = FakeTime(), [], [], {}

    def handler(request):
        key = request.headers["authorization"].removeprefix("Bearer ")
        count[key] = count.get(key, 0) + 1
        seen.append(key)
        return handler_map(key, count[key])

    def sleep(s):
        ft.sleep(s)
        sleeps.append(s)

    p = OpenAICompatProvider(
        "http://x.test/v1", "m", keys, transport=httpx.MockTransport(handler),
        max_retry_wait_s=budget, sleep=sleep, clock=ft.clock,
    )  # fmt: skip
    return p, sleeps, seen


def _r429(s):
    return httpx.Response(429, headers={"retry-after": str(s)})


def test_429_rotates_to_next_key_without_sleeping():
    p, sleeps, seen = _rotating(lambda k, n: _r429(600) if k == "k_a" else OK, ["k_a", "k_b"])
    assert p.complete(MSGS, {}, 0.0).text == "{}"
    assert sleeps == [] and seen == ["k_a", "k_b"]
    p.complete(MSGS, {}, 0.0)  # k_a is still cooling: stays on k_b
    assert seen[2:] == ["k_b"]


def test_all_keys_cooling_sleeps_until_earliest_then_succeeds():
    p, sleeps, seen = _rotating(
        lambda k, n: _r429({"k_a": 30, "k_b": 10}[k]) if n == 1 else OK, ["k_a", "k_b"]
    )
    assert p.complete(MSGS, {}, 0.0).text == "{}"
    assert sleeps == [10.0] and seen == ["k_a", "k_b", "k_b"]


def test_all_keys_cooling_beyond_budget_names_the_budget():
    p, sleeps, _ = _rotating(lambda k, n: _r429(600), ["k_a", "k_b"], budget=60)
    with pytest.raises(LLMUnavailable, match="exceeds the 60s wait budget") as e:
        p.complete(MSGS, {}, 0.0)
    assert sleeps == [] and "k_a" not in str(e.value) and "k_b" not in str(e.value)


def test_401_key_is_skipped_for_the_process():
    p, _, seen = _rotating(
        lambda k, n: httpx.Response(401, json={"error": {"message": "bad"}}) if k == "k_a" else OK,
        ["k_a", "k_b"],
    )
    p.complete(MSGS, {}, 0.0)
    p.complete(MSGS, {}, 0.0)
    assert seen == ["k_a", "k_b", "k_b"]


def test_all_keys_dead_gives_the_auth_error():
    p, _, _ = _rotating(lambda k, n: httpx.Response(401, json={"error": {"message": "bad"}}), ["k_a", "k_b"])
    with pytest.raises(LLMUnavailable, match="HTTP 401") as e:
        p.complete(MSGS, {}, 0.0)
    assert "k_a" not in str(e.value)


def test_read_keys_plural_and_single(monkeypatch):
    from keystone_agent.llm.gateway import read_keys

    monkeypatch.setenv("T_KEYS", " a, b ,,a")
    monkeypatch.setenv("T_KEY", "c")
    assert read_keys("T_KEY") == ["a", "b", "c"]
    monkeypatch.delenv("T_KEYS")
    assert read_keys("T_KEY") == ["c"]


def test_reasoning_effort_only_when_set():
    bodies = []

    def handler(request):
        bodies.append(json.loads(request.content))
        return OK

    for eff in (None, "low"):
        OpenAICompatProvider(
            "http://x.test/v1", "m", "k", transport=httpx.MockTransport(handler),
            reasoning_effort=eff,
        ).complete(MSGS, {}, 0.0)  # fmt: skip
    assert "reasoning_effort" not in bodies[0] and bodies[1]["reasoning_effort"] == "low"


def test_groq_profile_extractor_low_planner_default():
    from keystone_agent.config import PROFILES

    assert PROFILES["groq"]["extractor"]["reasoning_effort"] == "low"
    assert "reasoning_effort" not in PROFILES["groq"]["planner"]


def test_call_deadline_caps_the_total_even_with_a_huge_wait_budget():
    """A 3000 s retry budget must not let one call wait for hours: the deadline wins."""
    sleeps: list[float] = []
    p, calls = _retrying([httpx.Response(429, headers={"retry-after": "100"})], sleeps, budget=3000)
    p.deadline_s = 250
    with pytest.raises(LLMUnavailable, match="call deadline"):
        p.complete(MSGS, {}, 0.0)
    assert sum(sleeps) <= 250 and len(calls) == 3


def test_each_request_gets_a_timeout_no_longer_than_the_time_left():
    sleeps: list[float] = []
    p, calls = _retrying([httpx.Response(429, headers={"retry-after": "100"}), OK], sleeps, budget=3000)
    p.deadline_s = 150
    p.complete(MSGS, {}, 0.0)
    assert calls[1].extensions["timeout"]["read"] == 50  # 150 s deadline minus the 100 s waited


def test_deadline_is_a_hard_cap_on_a_slowly_trickling_body():
    ticks = {"t": 0.0}

    class Trickle(httpx.SyncByteStream):
        def __iter__(self):
            for b in b'{"choices":[]}':
                ticks["t"] += 0.5  # each chunk arrives "in time", the whole body does not
                yield bytes([b])

    p = OpenAICompatProvider(
        "http://x.test/v1", "m", "k", deadline_s=1.0, clock=lambda: ticks["t"],
        transport=httpx.MockTransport(lambda r: httpx.Response(200, stream=Trickle())),
    )  # fmt: skip
    with pytest.raises(LLMUnavailable, match="deadline"):
        p.complete(MSGS, {}, 0.0)


def test_complete_json_shares_one_deadline_across_repairs():
    seen: list[float] = []

    class P:
        name, model, deadline_s = "p", "m", 600

        def complete(self, messages, schema, temperature, deadline_s=None):
            seen.append(deadline_s)
            return RawCompletion("not json", None, None)

    with pytest.raises(LLMOutputInvalid):
        Gateway(P(), "live", None, {}).complete_json("r", MSGS, Out)
    assert len(seen) == 3 and seen[0] <= 600 and seen[2] <= seen[0]


def test_all_keys_on_a_daily_limit_fail_fast_and_name_the_limit():
    body = {"error": {"message": "Rate limit reached on tokens per day (TPD): Limit 100000. Try again in 7m12s"}}
    sleeps: list[float] = []
    p, sleeps, seen = _rotating(
        lambda k, n: httpx.Response(429, headers={"retry-after": "432"}, json=body), ["k_a", "k_b", "k_c"]
    )
    with pytest.raises(LLMUnavailable, match=r"\(tokens per day\); daily limit, retry-after 432s"):
        p.complete(MSGS, {}, 0.0)
    assert seen == ["k_a", "k_b", "k_c"] and not sleeps  # every key tried once, no pointless wait


def test_deadline_hit_during_repair_is_invalid_output_not_unavailable(monkeypatch):
    import time
    import types

    from keystone_agent.llm import gateway as gw

    now = [0.0]  # fake monotonic clock: no real sleeps
    monkeypatch.setattr(gw, "time", types.SimpleNamespace(monotonic=lambda: now[0], perf_counter=time.perf_counter))

    class Slow(Scripted):
        deadline_s = 0.05

        def complete(self, messages, schema, temperature, deadline_s=None):
            now[0] += 0.06  # slow and invalid: the deadline is gone before the repair
            return super().complete(messages, schema, temperature)

    with pytest.raises(LLMOutputInvalid) as ei:
        Gateway(Slow("bad", '{"n": 1}'), "live", None, {}).complete_json("r", MSGS, Out)
    assert ei.value.last_text == "bad" and ei.value.errors
    # no completion yet: still unavailable
    class Never(Slow):
        deadline_s = 0

    with pytest.raises(LLMUnavailable):
        Gateway(Never("x"), "live", None, {}).complete_json("r", MSGS, Out)


def _gemini_429(delay="37s", quota="GenerateRequestsPerDayPerProjectPerModel-FreeTier"):
    body = [{"error": {"code": 429, "status": "RESOURCE_EXHAUSTED", "message": "quota", "details": [
        {"@type": "type.googleapis.com/google.rpc.RetryInfo", "retryDelay": delay},
        {"@type": "type.googleapis.com/google.rpc.QuotaFailure", "violations": [{"quotaId": quota}]},
    ]}}]
    return httpx.Response(429, json=body)


def test_gemini_429_body_retry_delay_is_waited_out():
    sleeps: list[float] = []
    p, calls = _retrying([_gemini_429(quota="GenerateRequestsPerMinutePerProjectPerModel-FreeTier"), OK], sleeps)
    assert p.complete(MSGS, {}, 0.0).text == "{}"
    assert sleeps == [37.0] and len(calls) == 2


def test_gemini_429_names_the_quota_and_ignores_extra_fields():
    p, _ = _retrying([_gemini_429(delay="3600s")], [])
    with pytest.raises(LLMUnavailable, match=r"\(requests per day\)") as e:
        p.complete(MSGS, {}, 0.0)
    assert e.value.retry_after_s == 3600
    extra = {"choices": [{"message": {"content": "{}", "extra_content": {"google": {"thought_signature": "x"}}}}]}
    p, _ = _retrying([httpx.Response(200, json=extra)], [])
    assert p.complete(MSGS, {}, 0.0).text == "{}"


def test_gemini_profile_omits_seed_groq_keeps_it(monkeypatch):
    from keystone_agent.config import load_config

    monkeypatch.setenv("GEMINI_API_KEY", "g")
    monkeypatch.setenv("GROQ_API_KEY", "q")
    bodies = {}
    for prof in ("gemini", "groq"):
        cfg = load_config(profile=prof).llm.planner

        def handler(request, prof=prof):
            bodies[prof] = json.loads(request.content)
            return httpx.Response(200, json={"choices": [{"message": {"content": "{}"}}]})

        p = make_provider(cfg)
        p.transport = httpx.MockTransport(handler)
        p.complete(MSGS, {}, 0.0)
    assert "seed" not in bodies["gemini"] and bodies["groq"]["seed"] == 0


def _paced(handler_resps, keys, budget=300):
    """Two-key provider on a fake clock; returns (provider, requests-by-key list, FakeTime)."""
    ft, seen = FakeTime(), []

    def handler(request):
        seen.append(request.headers["authorization"].removeprefix("Bearer "))
        return handler_resps[len(seen) - 1]

    p = OpenAICompatProvider(
        "http://x.test/v1", "m", keys, transport=httpx.MockTransport(handler),
        max_retry_wait_s=budget, sleep=ft.sleep, clock=ft.clock, deadline_s=10**9,
    )  # fmt: skip
    return p, seen, ft


def _ok(rem, reset):
    return httpx.Response(
        200, json={"choices": [{"message": {"content": "{}"}}]},
        headers={"x-ratelimit-remaining-tokens": str(rem), "x-ratelimit-reset-tokens": reset},
    )  # fmt: skip


def test_pacing_skips_a_key_without_room_and_never_gets_a_429():
    p, seen, ft = _paced([_ok(100, "30s"), _ok(7000, "1s"), _ok(7000, "1s")], ["a", "b"])
    for _ in range(3):
        p.complete(MSGS, {}, 0.0)
    assert seen == ["a", "b", "b"] and ft.sleeps == []  # key a (100 left) is skipped until its reset


def test_pacing_sleeps_to_the_soonest_reset_when_every_key_is_out():
    p, seen, ft = _paced([_ok(0, "1m2.5s"), _ok(0, "20s"), _ok(5000, "1s")], ["a", "b"])
    for _ in range(3):
        p.complete(MSGS, {}, 0.0)
    assert seen == ["a", "b", "b"] and ft.sleeps == [20.0]


def test_pacing_ignored_without_headers_or_beyond_the_wait_budget():
    p, seen, ft = _paced([OK, OK], ["a", "b"])
    p.complete(MSGS, {}, 0.0)
    p.complete(MSGS, {}, 0.0)
    assert seen == ["a", "b"] and ft.sleeps == []
    p, seen, ft = _paced([_ok(0, "10m"), _ok(0, "10m"), OK], ["a", "b"], budget=60)
    p.complete(MSGS, {}, 0.0)
    p.complete(MSGS, {}, 0.0)
    p.complete(MSGS, {}, 0.0)  # waiting 10 min is over budget: send anyway, as before
    assert ft.sleeps == [] and len(seen) == 3


def test_duration_parser():
    from keystone_agent.llm.gateway import _duration_s

    assert _duration_s("18.562s") == 18.562 and _duration_s("1m2.5s") == 62.5 and _duration_s("250ms") == 0.25
    with pytest.raises(ValueError):
        _duration_s("soon")


class Quota:
    name, model = "p", "primary"

    def complete(self, messages, schema, temperature, deadline_s=None):
        raise LLMUnavailable("rate limited: HTTP 429", quota=True)


class Down(Quota):
    def complete(self, messages, schema, temperature, deadline_s=None):
        raise LLMUnavailable("provider returned HTTP 500")


def _fb():
    fb = Scripted('{"n": 2}')
    fb.name, fb.model = "q", "backup"
    return fb


def test_quota_failure_retries_once_on_the_fallback_and_records_it():
    fb = _fb()
    out, rec = Gateway(Quota(), "live", None, {}, fallback=fb).complete_json("r", MSGS, Out)
    assert out.n == 2 and (rec.provider, rec.model) == ("q", "backup") and len(fb.calls) == 1


def test_a_request_too_large_413_is_a_quota_failure_that_falls_back():
    err = {"error": {"message": "Request too large for model on tokens per minute (TPM)",
                     "code": "rate_limit_exceeded"}}
    p = OpenAICompatProvider("http://x.test/v1", "m", None,
                             transport=httpx.MockTransport(lambda r: httpx.Response(413, json=err)))
    with pytest.raises(LLMUnavailable) as exc:
        p.complete(MSGS, Out.model_json_schema(), 0.0)
    assert exc.value.quota
    fb = _fb()
    out, rec = Gateway(p, "live", None, {}, fallback=fb).complete_json("r", MSGS, Out)
    assert out.n == 2 and rec.model == "backup" and len(fb.calls) == 1


def test_non_quota_failure_does_not_fall_back():
    fb = _fb()
    with pytest.raises(LLMUnavailable):
        Gateway(Down(), "live", None, {}, fallback=fb).complete_json("r", MSGS, Out)
    assert fb.calls == []


def test_fallback_call_is_recorded_under_its_own_model_and_replays(tmp_path):
    cas = Cassette(tmp_path / "c.jsonl")
    Gateway(Quota(), "record", cas, {}, fallback=_fb()).complete_json("r", MSGS, Out)
    fb2 = _fb()
    out, rec = Gateway(Quota(), "replay", Cassette(tmp_path / "c.jsonl"), {}, fallback=fb2).complete_json("r", MSGS, Out)
    assert out.n == 2 and rec.model == "backup" and rec.cassette_hit and fb2.calls == []


def test_replay_miss_names_the_primary_model_not_the_fallback(tmp_path):
    g = Gateway(Quota(), "replay", Cassette(tmp_path / "c.jsonl"), {}, fallback=_fb())
    with pytest.raises(ReplayMiss) as e:
        g.complete_json("r", MSGS, Out)
    assert "primary" in str(e.value) and "backup" not in str(e.value)
    assert "no recording for this scenario" in str(e.value) and "--fake" in str(e.value)


def test_profile_and_missing_fallback_key(monkeypatch, capsys):
    from keystone_agent.config import PROFILES, load_config
    from keystone_agent.llm.gateway import make_fallback

    cfg = load_config(profile="groq+gemini")
    assert cfg.llm.planner.model == PROFILES["groq"]["planner"]["model"]
    assert cfg.llm.planner.fallback.api_key_env == "GEMINI_API_KEY"
    assert load_config(profile="groq").llm.planner.fallback is None
    for v in ("GEMINI_API_KEY", "GEMINI_API_KEYS"):
        monkeypatch.delenv(v, raising=False)
    assert make_fallback(cfg.llm.planner) is None and make_fallback(cfg.llm.extractor) is None
    assert capsys.readouterr().err.count("GEMINI_API_KEY is not set") == 1  # said once
    monkeypatch.setenv("GEMINI_API_KEY", "k")
    assert make_fallback(cfg.llm.planner).model == cfg.llm.planner.fallback.model


def test_daily_limit_with_a_short_retry_delay_fails_at_once_not_after_retries():
    body = {"error": {"message": "Rate limit reached on tokens per day (TPD). Try again in 5s"}}
    sleeps: list[float] = []
    p, calls = _retrying([httpx.Response(429, headers={"retry-after": "5"}, json=body)], sleeps)
    with pytest.raises(LLMUnavailable, match="daily limit") as ei:
        p.complete(MSGS, {}, 0.0)
    assert ei.value.quota and sleeps == [] and len(calls) == 1


def test_http_date_retry_after_falls_back_to_the_body_retry_delay():
    body = [{"error": {"details": [{"@type": "type.googleapis.com/google.rpc.RetryInfo", "retryDelay": "7s"}]}}]
    sleeps: list[float] = []
    p, _ = _retrying([httpx.Response(429, headers={"retry-after": "Wed, 21 Oct 2027 07:28:00 GMT"}, json=body), OK], sleeps)
    p.complete(MSGS, {}, 0.0)
    assert sleeps == [7.0]


@pytest.mark.parametrize("profile", ["groq", None])
def test_groq_replay_reads_a_gemini_entry_recorded_under_groq_gemini(tmp_path, profile):
    from keystone_agent.config import load_config
    from keystone_agent.host import build_gateways

    both = load_config(profile="groq+gemini").llm.planner
    primary = Quota()
    primary.name, primary.model = make_provider(both).name, both.model
    fb = make_provider(both.fallback)
    cas = Cassette(tmp_path / "cassettes" / "S" / "calls.jsonl")  # the path both profiles share
    rec_fb = FakeProvider(lambda m: '{"n": 2}', model=fb.model)
    rec_fb.name = fb.name
    Gateway(primary, "record", cas, {}, fallback=rec_fb).complete_json("r", MSGS, Out)
    cfg = load_config(profile="groq").model_copy(update={"profile": profile})  # None: a toml with the same models
    planner, _ = build_gateways(cfg, "S", "replay", tmp_path)
    out, rec = planner.complete_json("r", MSGS, Out)
    assert out.n == 2 and rec.model == both.fallback.model and rec.cassette_hit


def test_paced_key_and_cooling_key_waits_for_the_earlier_one_not_the_doomed_one():
    now, used, sleeps = [100.0], [], []

    def handler(req):
        used.append(req.headers["authorization"])
        return httpx.Response(200, json={"choices": [{"message": {"content": '{"n": 1}'}}], "usage": {}})

    def sleep(s):
        sleeps.append(s)
        now[0] += s

    p = OpenAICompatProvider(
        "http://x", "m", ["k0", "k1"], transport=httpx.MockTransport(handler), sleep=sleep, clock=lambda: now[0]
    )
    p._pace[0] = {"tokens": (0.0, 130.0)}  # k0 is out of tokens until t=130
    p._cool[1] = 105.0  # k1 frees at t=105
    p.complete(MSGS, {}, 0.0)
    assert used == ["Bearer k1"] and sleeps == [5.0]


def test_exhausted_503_falls_back_but_connection_error_and_400_do_not():
    def prov(handler):
        t = [0.0]
        return OpenAICompatProvider(
            "http://x", "m", "k", transport=httpx.MockTransport(handler), max_retry_attempts=1,
            sleep=lambda s: t.__setitem__(0, t[0] + s), clock=lambda: t[0],
        )

    def boom(req):
        raise httpx.ConnectError("down")

    fb = _fb()
    out, rec = Gateway(prov(lambda r: httpx.Response(503)), "live", None, {}, fallback=fb).complete_json("r", MSGS, Out)
    assert out.n == 2 and rec.model == "backup"  # overload falls back on purpose
    for handler in (boom, lambda r: httpx.Response(400)):
        fb = _fb()
        with pytest.raises(LLMUnavailable):
            Gateway(prov(handler), "live", None, {}, fallback=fb).complete_json("r", MSGS, Out)
        assert fb.calls == []


def test_repairs_stay_on_the_fallback_once_it_answered():
    fb = Scripted("bad", '{"n": 3}')
    fb.name, fb.model = "q", "backup"
    primary_calls = []

    class Busy(Quota):
        def complete(self, messages, schema, temperature, deadline_s=None):
            primary_calls.append(1)
            raise LLMUnavailable("rate limited: HTTP 429", quota=True)

    out, rec = Gateway(Busy(), "live", None, {}, fallback=fb).complete_json("r", MSGS, Out)
    assert out.n == 3 and rec.repairs == 1 and len(fb.calls) == 2 and primary_calls == [1]


def test_429_with_paced_key_does_not_spin_and_signals_quota():
    t = {"now": 0.0}

    def clock():
        t["now"] += 0.05
        return t["now"]

    sent = []

    def h(req):
        sent.append(1)
        return httpx.Response(429, headers={"retry-after": "20"}, json={"error": {"message": "tokens per minute"}})

    p = OpenAICompatProvider("http://x/v1", "m", ["k0", "k1"], transport=httpx.MockTransport(h),
                             clock=clock, sleep=lambda s: None, max_retry_wait_s=10, deadline_s=60)
    p._pace[1] = {"tokens": (0.0, 1000.0)}
    with pytest.raises(LLMUnavailable) as e:
        p.complete(MSGS, {}, 0.0)
    assert e.value.quota and len(sent) <= 2


@pytest.fixture
def stalled_body_server():
    """A localhost server that sends one chunk of a body and then stalls; torn down cleanly."""
    import socket
    import threading

    stop = threading.Event()
    srv = socket.socket()
    srv.bind(("127.0.0.1", 0))
    srv.listen(1)
    srv.settimeout(5)

    def serve():
        try:
            c, _ = srv.accept()
        except OSError:
            return
        with c:
            c.recv(65536)
            c.sendall(b"HTTP/1.1 200 OK\r\nTransfer-Encoding: chunked\r\n\r\n1\r\n{\r\n")
            stop.wait(10)

    t = threading.Thread(target=serve, daemon=True)
    t.start()
    yield f"http://127.0.0.1:{srv.getsockname()[1]}/v1"
    stop.set()
    t.join(5)
    srv.close()


@pytest.mark.parametrize("clock_rate", [1.0, 0.5])  # 0.5: the watchdog fires before the clock hits the deadline
def test_deadline_is_a_hard_cap_when_the_body_stalls(stalled_body_server, clock_rate):
    import time

    p = OpenAICompatProvider(stalled_body_server, "m", None, deadline_s=0.7,
                             clock=lambda: time.monotonic() * clock_rate)
    t0 = time.monotonic()
    with pytest.raises(LLMUnavailable, match="deadline"):
        p.complete(MSGS, {}, 0.0)
    assert time.monotonic() - t0 < 4


def test_latency_leaves_out_rate_limit_sleeps():
    # R78: a free-tier 429 sleep is queueing, not model time
    class Sleepy(FakeProvider):
        waited_s = 0.0

        def complete(self, messages, schema, temperature, **_):
            self.waited_s += 30.0  # as if the provider slept 30 s on a 429
            return super().complete(messages, schema, temperature)

    g = Gateway(Sleepy(lambda m: '{"x": 1}'), mode="live", cassette=None, pricing={})

    class X(BaseModel):
        x: int

    _, record = g.complete_json("planner", [{"role": "user", "content": "hi"}], X)
    assert record.latency_ms == 0.0  # the 30 s "sleep" is far longer than the real call


def test_latency_leaves_out_pacing_sleeps():
    # every key is out of room, so the provider sleeps (fake clock, nothing really sleeps)
    p, _, ft = _paced([_ok(0, "20s"), _ok(0, "20s"), _ok(5000, "1s")], ["a", "b"])
    p.complete(MSGS, {}, 0.0)
    p.complete(MSGS, {}, 0.0)
    g = Gateway(p, mode="live", cassette=None, pricing={})

    class X(BaseModel):
        x: int

    p.transport = httpx.MockTransport(lambda r: httpx.Response(
        200, json={"choices": [{"message": {"content": '{"x": 1}'}}]}, headers={
            "x-ratelimit-remaining-tokens": "0", "x-ratelimit-reset-tokens": "20s"}))
    p._client = None  # the client is kept between calls: take the new transport
    before = p.waited_s
    _, record = g.complete_json("planner", [{"role": "user", "content": "hi"}], X)
    assert p.waited_s - before == 20.0 and ft.sleeps[-1] == 20.0
    assert record.latency_ms < 20_000  # the 20 s pacing wait is not model time


# --- A11: a tool_use_failed 400 is a repairable output ---

TOOL_400 = {"error": {"code": "tool_use_failed", "message": "Tool choice is none, but model called a tool"}}
OK3 = {"choices": [{"message": {"content": '{"n": 3}'}}], "usage": {"prompt_tokens": 10, "completion_tokens": 5}}


def _tool_gateway(replies, keys="k_a", mode="live", cassette=None, fallback=None):
    bodies, seen = [], []

    def handler(request):
        bodies.append(json.loads(request.content))
        seen.append(request.headers["authorization"])
        return replies.pop(0)

    p = OpenAICompatProvider("http://x.test/v1", "m", keys, transport=httpx.MockTransport(handler))
    return Gateway(p, mode, cassette, {}, fallback=fallback), p, bodies, seen


def test_tool_use_failed_then_valid_json_is_one_repair():
    g, p, bodies, _ = _tool_gateway([httpx.Response(400, json=TOOL_400), httpx.Response(200, json=OK3)])
    out, rec = g.complete_json("r", MSGS, Out)
    assert out.n == 3 and rec.repairs == 1 and rec.provider_errors == ["tool_use_failed"]
    assert (rec.input_tokens, rec.output_tokens) == (None, None)  # unknown usage on one attempt makes the sum unknown, as for json_validate_failed
    assert bodies[1]["messages"][-1] == {
        "role": "user", "content": "Answer with one JSON object only; there are no tools to call.",
    }  # fmt: skip
    assert len(bodies[1]["messages"]) == len(MSGS) + 1
    assert p._cool == {} and p._dead == set()


def test_tool_use_failed_every_attempt_raises_output_invalid_with_record():
    g, p, _, seen = _tool_gateway([httpx.Response(400, json=TOOL_400) for _ in range(3)])
    with pytest.raises(LLMOutputInvalid) as e:
        g.complete_json("r", MSGS, Out)
    assert len(seen) == 3 and e.value.record.repairs == 2
    assert e.value.record.provider_errors == ["tool_use_failed"] * 3
    assert p._cool == {} and p._dead == set()


def test_tool_use_failed_keeps_keys_and_does_not_use_the_fallback():
    fb = Scripted('{"n": 9}')
    g, p, _, seen = _tool_gateway(
        [httpx.Response(400, json=TOOL_400), httpx.Response(200, json=OK3)], keys=["k_a", "k_b"], fallback=fb
    )
    out, _ = g.complete_json("r", MSGS, Out)
    assert out.n == 3 and fb.calls == []
    assert p._cool == {} and p._dead == set() and len(seen) == 2


def test_tool_use_failed_record_then_replay_same_sequence(tmp_path: Path):
    path = tmp_path / "c.jsonl"
    g1, _, _, _ = _tool_gateway(
        [httpx.Response(400, json=TOOL_400), httpx.Response(200, json=OK3)], mode="record", cassette=Cassette(path)
    )
    out1, r1 = g1.complete_json("r", MSGS, Out)
    g2, _, bodies, _ = _tool_gateway([], mode="replay", cassette=Cassette(path))  # an empty list would raise on any call
    out2, r2 = g2.complete_json("r", MSGS, Out)
    assert bodies == [] and out2 == out1 and r2.cassette_hit is True
    assert r2.repairs == 1 and r2.provider_errors == ["tool_use_failed"]
    assert (r2.input_tokens, r2.output_tokens) == (r1.input_tokens, r1.output_tokens)


def test_another_400_is_still_unavailable():
    g, _, _, seen = _tool_gateway([httpx.Response(400, json={"error": {"code": "context_length_exceeded"}})])
    with pytest.raises(LLMUnavailable, match="HTTP 400"):
        g.complete_json("r", MSGS, Out)
    assert len(seen) == 1


def _answer(text='{"n": 1}') -> httpx.Response:
    return httpx.Response(200, json={"choices": [{"message": {"content": text}}], "usage": {}})


def test_a_slow_address_is_given_up_quickly_then_tried_once_more():
    """A dead IPv6 route must cost seconds, not the system's 21 s, on every call."""
    connects = []

    def handler(request: httpx.Request) -> httpx.Response:
        connects.append(request.extensions["timeout"]["connect"])
        if len(connects) == 1:
            raise httpx.ConnectTimeout("dead route", request=request)
        return _answer()

    p = OpenAICompatProvider("http://x/v1", "m", "k", transport=httpx.MockTransport(handler))
    assert p.complete(MSGS, {}, 0.0).text == '{"n": 1}'
    assert connects[0] <= 3 < connects[1]


def test_calls_share_one_connection_pool_and_survive_a_closed_connection():
    seen = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        if len(seen) == 2:
            raise httpx.RemoteProtocolError("server disconnected", request=request)
        return _answer()

    p = OpenAICompatProvider("http://x/v1", "m", "k", transport=httpx.MockTransport(handler))
    p.complete(MSGS, {}, 0.0)
    client = p._client
    assert p.complete(MSGS, {}, 0.0).text == '{"n": 1}'
    assert p._client is client and len(seen) == 3


def test_a_usable_fallback_shortens_the_rate_limit_wait(monkeypatch):
    backup = ProviderConfig(kind="openai_compat", base_url="http://y/v1", model="b", api_key_env="BACKUP_KEY")
    cfg = ProviderConfig(kind="openai_compat", base_url="http://x/v1", model="a", fallback=backup)
    monkeypatch.delenv("BACKUP_KEY", raising=False)
    monkeypatch.delenv("BACKUP_KEYS", raising=False)
    assert make_provider(cfg).max_retry_wait_s == cfg.max_retry_wait_s
    monkeypatch.setenv("BACKUP_KEY", "k")
    assert make_provider(cfg).max_retry_wait_s == 10
