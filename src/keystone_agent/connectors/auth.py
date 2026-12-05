"""Google OAuth and Slack token handling. Secrets live outside the repo, mode 0600."""
from __future__ import annotations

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
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            os.fchmod(f.fileno(), 0o600)
            f.write(text)
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


def google_login(client_secrets: Path, token_path: Path | None = None) -> None:
    token_path = token_path or DEFAULT_DIR / GOOGLE_TOKEN
    flow = InstalledAppFlow.from_client_secrets_file(str(client_secrets), GOOGLE_SCOPES)
    _write_secret(token_path, flow.run_local_server(port=0).to_json())


def _load_google(token_path: Path) -> Credentials:
    try:
        return Credentials.from_authorized_user_file(str(token_path), GOOGLE_SCOPES)
    except (OSError, ValueError) as e:  # missing, unreadable or malformed token file
        raise ConnectorAuthError("no Google token: run `keystone connect google`", "gmail") from e


def google_access_token(token_path: Path | None = None) -> str:
    token_path = token_path or DEFAULT_DIR / GOOGLE_TOKEN
    creds = _load_google(token_path)
    if not creds.valid:
        try:
            creds.refresh(Request())
        except GoogleAuthError as e:
            raise ConnectorAuthError("Google token refresh failed: run `keystone connect google`",
                                     "gmail") from e
        _write_secret(token_path, creds.to_json())
    return creds.token


def google_status(token_path: Path | None = None) -> str:
    """Local check only (no network): present, valid, or expired."""
    try:
        creds = _load_google(token_path or DEFAULT_DIR / GOOGLE_TOKEN)
    except ConnectorAuthError:
        return "missing"
    if creds.valid:
        return "valid"
    return "expired, will refresh" if creds.refresh_token else "expired, re-run connect"


def slack_save(token: str, path: Path | None = None) -> None:
    _write_secret(path or DEFAULT_DIR / SLACK_TOKEN, token.strip())


def slack_token(path: Path | None = None) -> str | None:
    if env := os.environ.get("SLACK_BOT_TOKEN"):
        return env
    path = path or DEFAULT_DIR / SLACK_TOKEN
    return path.read_text(encoding="utf-8").strip() or None if path.is_file() else None
