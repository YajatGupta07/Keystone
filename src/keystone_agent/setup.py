"""First-run setup: saved keys, the setup wizard and the doctor. Keys never leave the files."""
from __future__ import annotations

import getpass
import importlib
import json
import os
import re
import shutil
import sys
from collections.abc import MutableMapping
from pathlib import Path

import typer

from keystone_agent.config import PROFILES
from keystone_agent.connectors import auth
from keystone_agent.connectors.config import DEFAULT_DIR, FILE_NAME
from keystone_agent.harness.simulation import REPO_ROOT
from keystone_agent.llm.gateway import read_keys

KEYS_DIR = DEFAULT_DIR
DOTENV_DIR: Path | None = None  # None = the repo root, never the current directory
# only these names are taken from the files: a stray .env must not set PATH or proxies
ALLOWED = frozenset({"GROQ_API_KEY", "GROQ_API_KEYS", "GEMINI_API_KEY", "GEMINI_API_KEYS",
                     "KEYSTONE_PROFILE", "SLACK_BOT_TOKEN", "KEYSTONE_SETUP_DONE"})
KEYS_NAME = "keys.env"
CASSETTE = REPO_ROOT / "cassettes" / "A3" / "calls.jsonl"
DONE = "KEYSTONE_SETUP_DONE"
GROQ, GEMINI, PROFILE = "GROQ_API_KEYS", "GEMINI_API_KEY", "KEYSTONE_PROFILE"
_DEPS = ("typer", "mcp", "httpx", "pydantic", "yaml", "google.auth", "google_auth_oauthlib")


def parse_env(text: str) -> dict[str, str]:
    """``KEY=VALUE`` lines: blanks and ``#`` comments skipped, optional ``export`` and quotes,
    `` #`` ends an unquoted value, a line with an unbalanced quote is skipped."""
    out: dict[str, str] = {}
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        key = re.sub(r"^export\s+", "", key.strip()).strip()
        value = value.strip()
        if value[:1] in ("'", '"'):
            m = re.fullmatch(r"(['\"])((?:(?!\1).)*)\1(?:\s+#.*)?", value)
            if not m:
                continue
            value = m.group(2)
        else:
            value = re.split(r"\s#", value, maxsplit=1)[0].strip()
        if key:
            out[key] = value
    return out


def _read(path: Path) -> dict[str, str]:
    try:
        return parse_env(path.read_text(encoding="utf-8-sig"))
    except FileNotFoundError:
        return {}
    except (OSError, UnicodeDecodeError):
        typer.echo(f"warning: cannot read {path} (not UTF-8 text?); skipped", err=True)
        return {}


def keys_file() -> Path:
    return KEYS_DIR / KEYS_NAME


def load_env(env: MutableMapping[str, str] | None = None) -> None:
    """Fill unset variables from ./.env then keys.env: real environment > .env > keys.env."""
    env = os.environ if env is None else env
    for path in ((DOTENV_DIR or REPO_ROOT) / ".env", keys_file()):
        for key, value in _read(path).items():
            if key in ALLOWED:
                env.setdefault(key, value)


def _save(values: dict[str, str]) -> None:
    text = "".join(f"{k}={v}\n" for k, v in values.items())
    if not auth._write_secret(keys_file(), text):
        typer.echo(f"warning: could not restrict access to {keys_file()}; "
                   "protect it yourself (it holds your API keys)")
    if sys.platform != "win32":
        os.chmod(keys_file().parent, 0o700)


def _tty() -> bool:
    return sys.stdin.isatty()


def _ask(prompt: str, secret: bool) -> str:
    if secret and _tty():
        return getpass.getpass(prompt).strip()  # never echoed
    typer.echo(prompt, nl=False)
    return sys.stdin.readline().strip()


def _valid(raw: str) -> bool:
    parts = raw.split(",")
    return all(p.strip() and not any(c.isspace() or c in "'\"#" for c in p.strip()) for p in parts)


def _key_step(label: str, var: str, saved: dict[str, str], hint: str) -> str | None:
    state = "saved" if saved.get(var) else "none"
    raw = _ask(f"{label} [{hint}; Enter = {'keep (saved)' if state == 'saved' else 'skip'}]: ",
               secret=True)
    if not raw:
        return saved.get(var)
    if not _valid(raw):
        typer.echo(f"  that does not look like a key, ignored ({label})")
        return saved.get(var)
    return raw


def _satisfiable(name: str, groq: str | None, gem: str | None) -> bool:
    """Is every key variable the named profile (and its fallbacks) uses available?"""
    if name not in PROFILES:
        return False
    have = {"GROQ_API_KEY": groq, "GEMINI_API_KEY": gem}
    needs = set()
    for role in PROFILES[name].values():
        for cfg in (role, role.get("fallback") or {}):
            if cfg.get("api_key_env"):
                needs.add(cfg["api_key_env"])
    return all(have.get(n) for n in needs)


def run_setup() -> None:
    try:
        saved = parse_env(keys_file().read_text(encoding="utf-8-sig"))
    except FileNotFoundError:
        saved = {}
    except (OSError, UnicodeDecodeError):  # rewriting it would destroy keys we cannot see
        typer.echo(f"error: cannot read {keys_file()}; fix or move it, nothing was changed", err=True)
        raise typer.Exit(2) from None
    groq = _key_step("Groq key(s)", GROQ, saved, "free at console.groq.com; comma-separate several")
    gem = _key_step("Gemini key", GEMINI, saved, "free at aistudio.google.com")
    values = {k: v for k, v in saved.items() if k not in (GROQ, GEMINI, PROFILE, DONE)}
    if groq:
        values[GROQ] = groq
    if gem:
        values[GEMINI] = gem
    profile = "+".join(n for n, v in (("groq", groq), ("gemini", gem)) if v)
    old = saved.get(PROFILE)
    if old and groq == saved.get(GROQ) and gem == saved.get(GEMINI) and _satisfiable(old, groq, gem):
        profile = old  # e.g. a hand-set "mix"
    if profile:
        values[PROFILE] = profile
    values[DONE] = "1"
    _save(values)
    typer.echo(f"saved: {keys_file()} (profile: {profile or 'none, the demo still works'})")

    if _ask("Connect real Gmail/Calendar/Slack later? Copy the example config [y/N]: ",
            secret=False).lower().startswith("y"):
        target = KEYS_DIR / FILE_NAME
        if target.exists():
            typer.echo(f"connectors config already exists, left alone: {target}")
        else:
            shutil.copyfile(REPO_ROOT / "connectors.example.toml", target)
            typer.echo(f"copied connectors.example.toml to {target}")
        typer.echo("next: keystone connect google --client-secrets PATH ; keystone connect slack ;"
                   f"\n      edit the party map in {target} ; keystone connectors status")

    snippet = {"mcpServers": {"keystone": {"command": "uv", "args": [
        "run", "--directory", str(REPO_ROOT), "keystone", "serve"]}}}
    typer.echo("Claude Desktop (claude_desktop_config.json):\n" + json.dumps(snippet, indent=2))


def _importable(name: str) -> bool:
    try:
        importlib.import_module(name)
    except ImportError:
        return False
    return True


def _count(n: int) -> str:
    return f"{n} key{'s' if n != 1 else ''}"


def run_doctor(connectors_status) -> None:
    py = sys.version_info
    typer.echo(f"python: {py.major}.{py.minor}.{py.micro}")
    uv = shutil.which("uv")
    typer.echo(f"uv: {uv or 'NOT FOUND (https://docs.astral.sh/uv/)'}")
    missing = [d for d in _DEPS if not _importable(d)]
    typer.echo(f"dependencies: {'ok' if not missing else 'MISSING ' + ', '.join(missing)}")
    groq, gem = read_keys("GROQ_API_KEY"), read_keys("GEMINI_API_KEY")
    typer.echo(f"groq: {_count(len(groq))}")
    typer.echo(f"gemini: {_count(len(gem))}")
    typer.echo(f"default profile: {os.environ.get(PROFILE) or 'none'}")
    cassette = CASSETTE.is_file()
    typer.echo(f"cassette: {'ok' if cassette else 'MISSING ' + str(CASSETTE)}")
    try:
        connectors_status()
    except typer.Exit:
        pass  # the status command already printed its own error
    live = "+".join(n for n, k in (("groq", groq), ("gemini", gem)) if k)
    if missing or not cassette:
        typer.echo("not ready: fix the items marked MISSING above")
    else:
        typer.echo("ready: demo" + (f" + live runs ({live})" if live else ""))
