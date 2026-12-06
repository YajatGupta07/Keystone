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
    "slack-token": re.compile(r"xox[abprs]-[A-Za-z0-9-]{10,}"),
    "google-oauth": re.compile(r"ya29\.[A-Za-z0-9_-]{20,}"),
    "google-refresh": re.compile(r"1//[A-Za-z0-9_-]{20,}"),
    "google-client-secret": re.compile(r"GOCSPX-[A-Za-z0-9_-]{10,}"),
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


def test_scanner_flags_synthetic_slack_token():
    assert _hits("t = '" + "xoxb-" + "1" * 12 + "'") == [(1, "slack-token")]


def test_tracked_connector_files_are_synthetic():
    try:
        out = subprocess.run(
            ["git", "ls-files", "-z", "--", "connectors*.toml", "**/connectors*.toml"],
            cwd=ROOT, capture_output=True, check=True,
        ).stdout
    except (OSError, subprocess.CalledProcessError):
        pytest.skip("git or repo unavailable")
    files = [f for f in out.decode().split("\0") if f]
    assert files, "connectors.example.toml should be tracked"
    bad = []
    for rel in files:
        for sid in re.findall(r"\b[UCTW][A-Z0-9]{8,}\b", (ROOT / rel).read_text()):
            if not re.fullmatch(r"0+\d?", sid[1:]):  # zeros, or zeros and a last digit
                bad.append(f"{rel}: {sid}")
        for addr in re.findall(r"[\w.+-]+@[\w.-]+", (ROOT / rel).read_text()):
            if not addr.endswith("@example.test"):
                bad.append(f"{rel}: {addr}")
    assert not bad, "non-synthetic address in tracked connector file: " + ", ".join(bad)


def test_live_smoke_redacts_addresses_and_tokens_from_failures(capsys):
    import importlib.util

    spec = importlib.util.spec_from_file_location("live_smoke", ROOT / "scripts" / "live_smoke.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)

    def boom():
        raise RuntimeError(
            "to ana@example.test or ana%40example.test with xoxb-1-2-x xapp-1-A-x ya29.a0Zz "
            "GOCSPX-abc 1//0gRefresh ok"
        )

    mod.step("demo", boom)
    out = capsys.readouterr().out
    assert out.count("[redacted]") == 7
    for leak in ("example.test", "xoxb", "xapp", "ya29", "GOCSPX", "1//0g"):
        assert leak not in out
