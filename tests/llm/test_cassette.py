import json
from pathlib import Path

from keystone.llm.cassette import Cassette
from keystone.llm.gateway import RawCompletion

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
    line = json.loads(path.read_text().splitlines()[0])
    assert set(line) == {"key", "text", "input_tokens", "output_tokens", "latency_ms"}


def test_get_returns_first_entry_and_persists_across_instances(tmp_path: Path):
    path = tmp_path / "c.jsonl"
    c = Cassette(path)
    c.put("k", RawCompletion("first", None, None), latency_ms=1.0)
    c.put("k", RawCompletion("second", None, None), latency_ms=2.0)
    assert Cassette(path).get("k") == RawCompletion("first", None, None)
