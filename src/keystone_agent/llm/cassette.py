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
    provider_error: str | None = None  # metadata only, never part of the cassette key


class CassetteCorrupt(Exception):
    """A cassette has a malformed line that is not a torn final write."""


class Cassette:
    def __init__(self, path: Path):
        self.path = Path(path)

    # shortcut: the key omits reasoning_effort and base_url (the groq profile sets one, so adding it
    # would orphan the recorded cassettes); re-record them, then add both to the key.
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
        """First stored entry for `key`, or None.

        A malformed LAST line is a torn write (a crash mid-append) and is skipped; a malformed
        line anywhere else means the file is damaged and raises ``CassetteCorrupt``.
        """
        if not self.path.exists():
            return None
        with self.path.open(encoding="utf-8") as f:
            lines = [(n, line.strip()) for n, line in enumerate(f, 1) if line.strip()]
        for index, (n, line) in enumerate(lines):
            try:
                entry = json.loads(line)
                entry_key = entry["key"]
            except (ValueError, KeyError, TypeError) as e:
                if index == len(lines) - 1:
                    continue
                raise CassetteCorrupt(f"{self.path}: malformed cassette line {n}") from e
            if entry_key == key:
                return entry
        return None

    def get(self, key: str) -> RawCompletion | None:
        entry = self.get_entry(key)
        if entry is None:
            return None
        return RawCompletion(entry["text"], entry["input_tokens"], entry["output_tokens"], entry.get("provider_error"))

    def _drop_torn_tail(self) -> None:
        """Cut a torn final write (no trailing newline) before appending, so the next entry
        starts on its own line instead of being glued to the garbage (which would then sit
        mid-file and make every later read raise ``CassetteCorrupt``)."""
        if not self.path.exists():
            return
        with self.path.open("rb+") as f:
            data = f.read()
            if data and not data.endswith(b"\n"):
                f.truncate(data.rfind(b"\n") + 1)

    def put(self, key: str, rc: RawCompletion, latency_ms: float = 0.0) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        entry = {
            "key": key,
            "text": rc.text,
            "input_tokens": rc.input_tokens,
            "output_tokens": rc.output_tokens,
            "latency_ms": latency_ms,
        }
        if rc.provider_error:  # absent in old cassettes and when empty
            entry["provider_error"] = rc.provider_error
        line = json.dumps(entry, ensure_ascii=False)
        self._drop_torn_tail()
        with self.path.open("a", encoding="utf-8") as f:
            f.write(line + "\n")
            f.flush()
            os.fsync(f.fileno())
