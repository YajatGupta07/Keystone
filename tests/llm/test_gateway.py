import json
from pathlib import Path

import httpx
import pytest
from pydantic import BaseModel

from buzzers_blaster.config import Price, ProviderConfig
from buzzers_blaster.llm.cassette import Cassette
from buzzers_blaster.llm.gateway import (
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

    def complete(self, messages, schema, temperature):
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
    monkeypatch.delenv("BUZZERS_BLASTER_LLM_DEBUG_DIR", raising=False)
    out, rec = _groq_400_then_ok().complete_json("decide", MSGS, Out)
    assert out.n == 3 and rec.repairs == 1 and rec.provider_errors == ["json_validate_failed"]


def test_debug_file_only_when_env_set_and_never_has_the_key(monkeypatch, tmp_path):
    monkeypatch.delenv("BUZZERS_BLASTER_LLM_DEBUG_DIR", raising=False)
    _groq_400_then_ok().complete_json("decide", MSGS, Out)
    assert not list(tmp_path.iterdir())
    monkeypatch.setenv("BUZZERS_BLASTER_LLM_DEBUG_DIR", str(tmp_path))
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
