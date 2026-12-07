"""Diagnostic log: a rotating file under ``$KEYSTONE_HOME/logs`` (default ``~/.keystone``).

Nothing goes to stdout or stderr. Every line carries the run id. Messages are scrubbed of
anything that looks like an API key or bearer token; callers must still never pass headers.
"""

from __future__ import annotations

import logging
import os
import re
from logging.handlers import RotatingFileHandler
from pathlib import Path

__all__ = ["log", "log_path", "set_run", "setup_logging"]

log = logging.getLogger("keystone")
log.addHandler(logging.NullHandler())  # a library until the CLI calls setup_logging
_run_id = "-"
_SECRET = re.compile(
    r"(?i)\b(?:api[_-]?key|key|token|authorization)\s*[=:]\s*(?:(?:bearer|basic)\s+)?[^\s&,;\"']+|"
    r"(?:bearer|basic)\s+\S+|\b(?:gsk_|AIza|sk-|xox[a-z]-|ya29\.)[A-Za-z0-9_.\-]{6,}"
)


def set_run(run_id: str) -> None:
    global _run_id
    _run_id = run_id


class _Scrub(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        record.run_id = _run_id
        record.msg = _SECRET.sub("[redacted]", record.getMessage())
        record.args = None
        if record.exc_info and not record.exc_text:  # a traceback can quote a key too
            record.exc_text = logging.Formatter().formatException(record.exc_info)
        if record.exc_text:
            record.exc_text = _SECRET.sub("[redacted]", record.exc_text)
        return True


def log_path() -> Path:
    home = os.environ.get("KEYSTONE_HOME")
    return (Path(home) if home else Path.home() / ".keystone") / "logs" / "keystone.log"


def setup_logging() -> Path | None:
    """Attach the rotating file handler once; None (and no logging) if the file cannot be made."""
    try:
        path = log_path()
    except RuntimeError:  # no home directory (a bare environment)
        return None
    for h in log.handlers:
        if isinstance(h, RotatingFileHandler) and Path(h.baseFilename) == path.resolve():
            return path
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        handler = RotatingFileHandler(path, maxBytes=1_000_000, backupCount=3, encoding="utf-8")
    except OSError:
        return None
    handler.addFilter(_Scrub())
    handler.setFormatter(logging.Formatter(
        "%(asctime)s %(levelname)s run=%(run_id)s %(message)s"))
    for old in [h for h in log.handlers if isinstance(h, RotatingFileHandler)]:
        log.removeHandler(old)
        old.close()
    log.addHandler(handler)
    log.setLevel(logging.INFO)
    log.propagate = False
    return path
