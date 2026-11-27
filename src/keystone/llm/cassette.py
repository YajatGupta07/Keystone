"""Append-only JSONL cassettes: record model calls once, replay them bit-for-bit."""

import hashlib
import json
import os
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class RawCompletion:
    text: str
    input_tokens: int | None
    output_tokens: int | None


class Cassette:
    def __init__(self, path: Path):
        self.path = Path(path)

    @staticmethod
    def key(provider: str, model: str, messages: list[dict], schema: dict, params: dict) -> str:
        canonical = json.dumps(
            {
                "provider": provider,
                "model": model,
                "messages": messages,
                "schema": schema,
                "params": params,
            },
            sort_keys=True,
            separators=(",", ":"),
            ensure_ascii=False,
        )
        return hashlib.sha256(canonical.encode("utf-8")).hexdigest()

    def get_entry(self, key: str) -> dict | None:
        """First stored entry for `key`, or None."""
        if not self.path.exists():
            return None
        with self.path.open(encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                entry = json.loads(line)
                if entry["key"] == key:
                    return entry
        return None

    def get(self, key: str) -> RawCompletion | None:
        entry = self.get_entry(key)
        if entry is None:
            return None
        return RawCompletion(entry["text"], entry["input_tokens"], entry["output_tokens"])

    def put(self, key: str, rc: RawCompletion, latency_ms: float = 0.0) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        line = json.dumps(
            {
                "key": key,
                "text": rc.text,
                "input_tokens": rc.input_tokens,
                "output_tokens": rc.output_tokens,
                "latency_ms": latency_ms,
            },
            ensure_ascii=False,
        )
        with self.path.open("a", encoding="utf-8") as f:
            f.write(line + "\n")
            f.flush()
            os.fsync(f.fileno())
