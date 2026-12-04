"""Fail if a provider API key is committed in any tracked file."""
import re
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
PATTERNS = {
    "groq": re.compile(r"gsk_[A-Za-z0-9]{20,}"),
    "google": re.compile(r"AIza[0-9A-Za-z_-]{30,}"),
    "openai/anthropic": re.compile(r"(?<![A-Za-z0-9])sk-[A-Za-z0-9_-]{20,}"),
    "github-pat": re.compile(r"ghp_[A-Za-z0-9]{30,}"),
    "github-fine-pat": re.compile(r"github_pat_[A-Za-z0-9_]{30,}"),
}


def _hits(text: str) -> list[tuple[int, str]]:
    return [
        (n, name)
        for n, line in enumerate(text.splitlines(), 1)
        for name, rx in PATTERNS.items()
        if rx.search(line)
    ]


def test_no_provider_key_in_tracked_files():
    try:
        out = subprocess.run(
            ["git", "ls-files", "-z"], cwd=ROOT, capture_output=True, check=True
        ).stdout
    except (OSError, subprocess.CalledProcessError):
        pytest.skip("git or repo unavailable")
    found = []
    for rel in filter(None, out.decode().split("\0")):
        try:
            text = (ROOT / rel).read_text(encoding="utf-8")
        except (UnicodeDecodeError, OSError):
            continue  # binary, unreadable or deleted
        found += [f"{rel}:{n} ({name})" for n, name in _hits(text)]
    assert not found, "provider key pattern in tracked files: " + ", ".join(found)


def test_scanner_flags_synthetic_key():
    assert _hits("x = '" + "gsk_" + "A" * 24 + "'") == [(1, "groq")]
