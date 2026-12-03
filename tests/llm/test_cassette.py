import json
from pathlib import Path

from keystone_agent.llm.cassette import Cassette
from keystone_agent.llm.gateway import RawCompletion

MSGS = [{"role": "user", "content": "héllo"}]
PARAMS = {"temperature": 0.0, "seed": 0}


def test_key_is_deterministic_and_sensitive(tmp_path: Path):
    c = Cassette(tmp_path / "c.jsonl")
    k1 = c.key("p", "m", MSGS, {"a": 1}, PARAMS)
    assert k1 == c.key("p", "m", MSGS, {"a": 1}, PARAMS)
    assert len(k1) == 64
    assert k1 != c.key("p", "m2", MSGS, {"a": 1}, PARAMS)
    assert k1 != c.key("p", "m", MSGS + MSGS, {"a": 1}, PARAMS)


def test_put_get_roundtrip_and_creates_parents(tmp_path: Path):
    path = tmp_path / "deep" / "dir" / "c.jsonl"
    c = Cassette(path)
    assert c.get("k") is None
    c.put("k", RawCompletion("text", 3, 4), latency_ms=12.5)
    assert c.get("k") == RawCompletion("text", 3, 4)
    entry = c.get_entry("k")
    assert entry is not None and entry["latency_ms"] == 12.5
    line = json.loads(path.read_text(encoding="utf-8").splitlines()[0])
    assert set(line) == {"key", "text", "input_tokens", "output_tokens", "latency_ms"}


def test_get_returns_first_entry_and_persists_across_instances(tmp_path: Path):
    path = tmp_path / "c.jsonl"
    c = Cassette(path)
    c.put("k", RawCompletion("first", None, None), latency_ms=1.0)
    c.put("k", RawCompletion("second", None, None), latency_ms=2.0)
    assert Cassette(path).get("k") == RawCompletion("first", None, None)


def test_torn_trailing_line_is_skipped(tmp_path: Path):
    path = tmp_path / "c.jsonl"
    c = Cassette(path)
    c.put("k", RawCompletion("text", 1, 2))
    with path.open("a", encoding="utf-8") as f:
        f.write('{"key": "k2", "te')  # a crash mid-append: no newline, truncated JSON
    assert c.get("k") == RawCompletion("text", 1, 2)
    assert c.get("k2") is None


def test_put_after_torn_trailing_line_drops_the_torn_tail(tmp_path: Path):
    path = tmp_path / "c.jsonl"
    c = Cassette(path)
    c.put("k", RawCompletion("text", 1, 2))
    with path.open("a", encoding="utf-8") as f:
        f.write('{"key": "k2", "te')  # a crash mid-append (record mode resumes after it)
    c.put("k3", RawCompletion("three", None, None))
    c.put("k4", RawCompletion("four", None, None))
    assert c.get("k") == RawCompletion("text", 1, 2)
    assert c.get("k3") == RawCompletion("three", None, None)
    assert c.get("k4") == RawCompletion("four", None, None)
    assert len(path.read_text(encoding="utf-8").splitlines()) == 3


def test_malformed_middle_line_raises_corrupt(tmp_path: Path):
    import pytest

    from keystone_agent.llm.cassette import CassetteCorrupt

    path = tmp_path / "c.jsonl"
    c = Cassette(path)
    c.put("a", RawCompletion("1", None, None))
    with path.open("a", encoding="utf-8") as f:
        f.write("not json\n")
    c.put("b", RawCompletion("2", None, None))
    with pytest.raises(CassetteCorrupt, match="line 2"):
        c.get("b")


def test_provider_error_round_trips_and_old_entries_load(tmp_path):
    c = Cassette(tmp_path / "c.jsonl")
    c.put("k", RawCompletion("t", 1, 2, "json_validate_failed"))
    c.put("k2", RawCompletion("t", 1, 2))
    assert c.get("k").provider_error == "json_validate_failed" and c.get("k2").provider_error is None
