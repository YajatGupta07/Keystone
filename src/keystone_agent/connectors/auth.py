"""Google OAuth and Slack token handling. Secrets live outside the repo, mode 0600."""
from __future__ import annotations

import json
import os
import tempfile
from pathlib import Path

from google.auth.exceptions import GoogleAuthError
from google.auth.transport.requests import Request
from google.oauth2.credentials import Credentials
from google_auth_oauthlib.flow import InstalledAppFlow

from keystone_agent.connectors.base import ConnectorAuthError
from keystone_agent.connectors.config import DEFAULT_DIR

GOOGLE_SCOPES = [
    "https://www.googleapis.com/auth/gmail.send",
    "https://www.googleapis.com/auth/gmail.readonly",
    "https://www.googleapis.com/auth/calendar.events",
]
GOOGLE_TOKEN = "google_token.json"
SLACK_TOKEN = "slack_token"


def _write_secret(path: Path, text: str) -> None:
    """Atomic 0600 write: temp file in the same dir, chmod, rename."""
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    if path.parent == DEFAULT_DIR:
        os.chmod(DEFAULT_DIR, 0o700)  # tighten a dir created loose by hand
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            if hasattr(os, "fchmod"):
                os.fchmod(f.fileno(), 0o600)
            else:  # Windows: no fchmod; mkstemp's file is empty so chmod before writing is safe
                os.chmod(tmp, 0o600)
            f.write(text)
            f.flush()
            os.fsync(f.fileno())  # data on disk before the rename makes it visible
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


def google_login(client_secrets: Path, token_path: Path | None = None) -> None:
    token_path = token_path or DEFAULT_DIR / GOOGLE_TOKEN
    flow = InstalledAppFlow.from_client_secrets_file(str(client_secrets), GOOGLE_SCOPES)
    _write_secret(token_path, flow.run_local_server(port=0).to_json())


def _load_google(token_path: Path, channel: str = "gmail") -> Credentials:
    try:
        info = json.loads(token_path.read_text(encoding="utf-8"))
        if not isinstance(info, dict):
            raise TypeError("token file is not a JSON object")
        return Credentials.from_authorized_user_info(info, GOOGLE_SCOPES)
    except Exception as e:  # any unreadable or malformed token is an auth problem, never a crash
        raise ConnectorAuthError("no usable Google token: run `keystone connect google`",
                                 channel) from e


def google_access_token(token_path: Path | None = None, channel: str = "gmail") -> str:
    token_path = token_path or DEFAULT_DIR / GOOGLE_TOKEN
    creds = _load_google(token_path, channel)
    if not creds.valid:
        try:
            creds.refresh(Request())
        except GoogleAuthError as e:
            raise ConnectorAuthError("Google token refresh failed: run `keystone connect google`",
                                     channel) from e
        try:
            _write_secret(token_path, creds.to_json())
        except OSError as e:  # fail closed: a token we cannot persist is not trusted
            raise ConnectorAuthError("cannot save the refreshed Google token", channel) from e
    return creds.token


def google_status(token_path: Path | None = None) -> str:
    """Local check only (no network): present, valid, or expired."""
    token_path = token_path or DEFAULT_DIR / GOOGLE_TOKEN
    if not token_path.is_file():
        return "missing"
    try:
        creds = _load_google(token_path)
    except ConnectorAuthError:
        return "invalid"
    if creds.valid:
        return "valid"
    return "expired, will refresh" if creds.refresh_token else "expired, re-run connect"


def slack_state() -> str:
    """``present``, ``missing`` or ``unreadable`` (a token file that cannot be read)."""
    try:
        return "present" if slack_token() else "missing"
    except ConnectorAuthError:
        return "unreadable"


def slack_save(token: str, path: Path | None = None) -> None:
    _write_secret(path or DEFAULT_DIR / SLACK_TOKEN, token.strip())


def slack_token(path: Path | None = None) -> str | None:
    if env := os.environ.get("SLACK_BOT_TOKEN"):
        return env
    path = path or DEFAULT_DIR / SLACK_TOKEN
    if not path.is_file():
        return None
    try:
        return path.read_text(encoding="utf-8").strip() or None
    except (OSError, UnicodeDecodeError):  # never echo the content: it is a secret
        raise ConnectorAuthError(
            f"cannot read the Slack token file {path}: run `keystone connect slack`", "slack"
        ) from None
