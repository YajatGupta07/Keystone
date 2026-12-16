"""Google OAuth and Slack token handling. Secrets live outside the repo: mode 0600 on POSIX,
a user-only ACL on Windows."""
from __future__ import annotations

import csv
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

from google.auth.exceptions import GoogleAuthError
from google.auth.transport.requests import Request
from google.oauth2.credentials import Credentials
from google_auth_oauthlib.flow import InstalledAppFlow

from keystone_agent.connectors.base import ConnectorAuthError
from keystone_agent.connectors.config import DEFAULT_DIR
from keystone_agent.logs import log

SHEETS_SCOPE = "https://www.googleapis.com/auth/spreadsheets"
GOOGLE_SCOPES = [
    "https://www.googleapis.com/auth/gmail.send",
    "https://www.googleapis.com/auth/gmail.readonly",
    "https://www.googleapis.com/auth/calendar.events",
    SHEETS_SCOPE,
]
GOOGLE_TOKEN = "google_token.json"
SLACK_TOKEN = "slack_token"
WEBHOOK_SECRET = "webhook_secret"


def _current_principal() -> str:
    """The icacls principal for the current user: its SID (``*S-1-5-...``, immune to name
    clashes) from ``whoami``, else DOMAIN\\USER, else the bare USERNAME with a warning."""
    try:
        out = subprocess.run(["whoami", "/user", "/fo", "csv", "/nh"], capture_output=True,
                             text=True, check=False, timeout=30).stdout or ""
        sid = (next(csv.reader([out.strip()]), None) or [""])[-1]
        if sid.startswith("S-1-"):
            return f"*{sid}"
    except (OSError, subprocess.SubprocessError, csv.Error):
        pass
    name = os.environ.get("USERNAME", "")
    domain = os.environ.get("USERDOMAIN", "")
    if name and domain:
        return f"{domain}\\{name}"
    if name:
        log.warning("could not look up the user SID or domain; granting %s by bare name", name)
    return name


def _user_only_acl(path: Path, directory: bool = False) -> bool:
    """Windows: drop inherited rights and grant only the current user (``icacls``, no shell).
    True on success; False when icacls is missing or fails (callers say so honestly)."""
    user = _current_principal()
    if not user:
        return False
    grant = f"{user}:(OI)(CI)F" if directory else f"{user}:F"
    try:
        done = subprocess.run(["icacls", str(path), "/inheritance:r", "/grant:r", grant],
                              capture_output=True, check=False, timeout=30)
    except (OSError, subprocess.SubprocessError):
        return False
    return done.returncode == 0


def _write_secret(path: Path, text: str) -> bool:
    """Atomic write, owner-only: temp file in the same dir, restrict, rename. Returns whether
    the owner-only protection was applied (always True on POSIX; on Windows only when
    ``icacls`` succeeded)."""
    win = sys.platform == "win32"
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    protected = True
    if path.parent == DEFAULT_DIR:
        if win:
            protected = _user_only_acl(DEFAULT_DIR, directory=True)
        else:
            os.chmod(DEFAULT_DIR, 0o700)  # tighten a dir created loose by hand
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            if win:  # the file is empty here, so it is restricted before any secret lands in it
                protected = _user_only_acl(Path(tmp)) and protected
            elif hasattr(os, "fchmod"):
                os.fchmod(f.fileno(), 0o600)
            else:  # no fchmod: the temp file is still empty, so chmod by name is safe
                os.chmod(tmp, 0o600)
            f.write(text)
            f.flush()
            os.fsync(f.fileno())  # data on disk before the rename makes it visible
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise
    return protected


def protection_note(protected: bool) -> str:
    """What to tell the user about a stored secret, honest per platform."""
    if sys.platform != "win32":
        return "mode 0600"
    return ("user-only ACL" if protected else
            "WARNING: could not restrict access (icacls failed); protect the file yourself")


def google_login(client_secrets: Path, token_path: Path | None = None) -> bool:
    """Run the OAuth flow and store the token; True when it is owner-only protected."""
    token_path = token_path or DEFAULT_DIR / GOOGLE_TOKEN
    flow = InstalledAppFlow.from_client_secrets_file(str(client_secrets), GOOGLE_SCOPES)
    return _write_secret(token_path, flow.run_local_server(port=0).to_json())


def _load_google(token_path: Path, channel: str = "gmail") -> Credentials:
    try:
        info = json.loads(token_path.read_text(encoding="utf-8"))
        if not isinstance(info, dict):
            raise TypeError("token file is not a JSON object")
        # the token's own scopes: an older token (no Sheets) must keep refreshing for Gmail/Calendar
        return Credentials.from_authorized_user_info(info)
    except Exception as e:  # any unreadable or malformed token is an auth problem, never a crash
        raise ConnectorAuthError("no usable Google token: run `keystone connect google`",
                                 channel) from e


def google_access_token(token_path: Path | None = None, channel: str = "gmail") -> str:
    token_path = token_path or DEFAULT_DIR / GOOGLE_TOKEN
    creds = _load_google(token_path, channel)
    if channel == "sheets" and SHEETS_SCOPE not in (creds.scopes or []):
        raise ConnectorAuthError("this Google token has no Sheets access: run `keystone connect google "
                                 "--client-secrets <your OAuth client json>` again and approve Sheets", channel)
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


def slack_save(token: str, path: Path | None = None) -> bool:
    return _write_secret(path or DEFAULT_DIR / SLACK_TOKEN, token.strip())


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


def webhook_save(secret: str, path: Path | None = None) -> bool:
    return _write_secret(path or DEFAULT_DIR / WEBHOOK_SECRET, secret.strip())


def webhook_secret(path: Path | None = None) -> str | None:
    """The webhook signing secret from its owner-only file, or None. Never from connectors.toml."""
    path = path or DEFAULT_DIR / WEBHOOK_SECRET
    if not path.is_file():
        return None
    try:
        return path.read_text(encoding="utf-8").strip() or None
    except (OSError, UnicodeDecodeError):  # never echo the content: it is a secret
        raise ConnectorAuthError(
            f"cannot read the webhook secret file {path}: run `keystone connect webhook`", "webhook"
        ) from None
