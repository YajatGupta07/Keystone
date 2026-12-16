"""Archive a finished run directory instead of deleting it: the ledger is the audit trail."""

from __future__ import annotations

import json
import os
import shutil
import sqlite3
from datetime import UTC, datetime, timedelta
from pathlib import Path

__all__ = ["archive_run", "check_archivable", "prune_archive", "unconfirmed_intents"]

_RUN_FILES = ("ledger.db", "world.db", "run.json", "slack_approvals.json", "webhooks.json", "sim_state.json")
_DB_SUFFIXES = ("", "-wal", "-shm", "-journal")
# everything a run writes into its directory; user files next to them are never moved
_ARTIFACTS = (
    *(f + s for f in ("ledger.db", "world.db") for s in _DB_SUFFIXES),
    "run.json", "slack_approvals.json", "webhooks.json", "sim_state.json", "sim_state.tmp", "playbooks",
)
_UNREADABLE = "<unreadable ledger>"
_STAMP = "%Y%m%dT%H%M%S%fZ"
_OPEN = ("awaiting_approval", "approved", "executed")  # asked or sent, never confirmed


def unconfirmed_intents(run_dir: Path, labels: bool = False) -> list[str]:
    """Keys of intents in ``run_dir``'s ledger that are neither confirmed nor closed. Opened
    read-only, so inspecting an old run never changes it (a WAL-mode database may still get
    its -shm/-wal files created by SQLite). A ledger that cannot be read or folded (locked,
    corrupt, newer schema) counts as pending: it yields ``["<unreadable ledger>"]``. With
    ``labels`` an intent shows its approval id (AP-...) when it has one, for people to read."""
    from keystone_agent.runtime.ledger import LedgerEvent
    from keystone_agent.runtime.state import fold

    db = Path(run_dir) / "ledger.db"
    if not db.is_file():
        return []
    try:
        conn = sqlite3.connect(f"{db.resolve().as_uri()}?mode=ro", uri=True)
        try:
            rows = conn.execute(
                "SELECT seq, branch_id, job_id, sim_time, wall_time, kind, payload, parent_seq"
                " FROM ledger_events WHERE branch_id = 'main' ORDER BY seq"
            ).fetchall()
        finally:
            conn.close()
        by_job: dict[str, list[LedgerEvent]] = {}
        for seq, branch, job, sim, wall, kind, payload, parent in rows:
            by_job.setdefault(job, []).append(LedgerEvent.model_validate({
                "seq": seq, "branch_id": branch, "job_id": job, "sim_time": sim,
                "wall_time": wall, "kind": kind, "payload": json.loads(payload), "parent_seq": parent,
            }))
        return [
            (rec.approval_id if labels and rec.approval_id else key)
            for events in by_job.values() for key, rec in fold(events).intents.items()
            if rec.status in _OPEN
        ]
    except Exception:  # noqa: BLE001  # fail closed: an audit trail we cannot read may hold pending intents
        return [_UNREADABLE]


def check_archivable(run_dir: Path, force: bool = False) -> None:
    """Raise the ``archive_run`` refusal without moving anything, so a caller can refuse
    before it closes a live session."""
    run_dir = Path(run_dir).resolve()
    if not any((run_dir / n).exists() for n in _RUN_FILES):
        return
    pending = unconfirmed_intents(run_dir, labels=True)
    if pending and not force:
        raise ValueError(
            f"the previous run in {run_dir} has {len(pending)} unconfirmed outbox intent(s) "
            f"({', '.join(pending[:3])}{'...' if len(pending) > 3 else ''}); finish or reject "
            "them, or pass --force to archive it anyway"
        )


def archive_run(run_dir: Path, force: bool = False, keep: int | None = None) -> Path | None:
    """Move an existing run to ``<parent>/archive/<UTC timestamp>/<name>``; return the new
    path, or None when there was no run. Afterwards older archives of the same name beyond the newest
    ``keep`` (default: config ``archive_keep``) are pruned. Raises ``ValueError`` when the old run still has
    unconfirmed outbox intents, unless ``force``."""
    run_dir = Path(run_dir).resolve()  # "." has no name to archive under
    if not any((run_dir / n).exists() for n in _RUN_FILES):
        return None
    check_archivable(run_dir, force)
    root = run_dir.parent / "archive"
    dest = root / _next_stamp(root) / run_dir.name
    dest.mkdir(parents=True)
    moved: list[str] = []
    try:
        for n in _ARTIFACTS:  # rename only, one artifact at a time: never a copy, never the dir
            if os.path.lexists(run_dir / n):
                os.replace(run_dir / n, dest / n)
                moved.append(n)
    except OSError as e:
        for n in reversed(moved):  # put back what moved, leave no half-archive
            try:
                os.replace(dest / n, run_dir / n)
            except OSError:
                pass
        shutil.rmtree(dest.parent, ignore_errors=True)
        try:
            dest.parent.parent.rmdir()  # only if now empty
        except OSError:
            pass
        raise ValueError(f"cannot archive the run in {run_dir} ({e}); "
                         f"close other Keystone processes using {run_dir}") from e
    if keep is None:
        from keystone_agent.config import load_config  # local: config reads keystone.toml

        keep = load_config().archive_keep
    prune_archive(dest.parent.parent, keep, run_dir.name)
    return dest


def _next_stamp(archive_root: Path) -> str:
    """Now, or just after the newest archive when the clock has not moved past it: two runs
    never share a folder, and the newest run always sorts last, so it is never the one pruned."""
    now = datetime.now(UTC)
    for p in archive_root.glob("*"):
        try:
            taken = datetime.strptime(p.name, _STAMP).replace(tzinfo=UTC)
        except ValueError:  # not a folder of ours
            continue
        now = max(now, taken + timedelta(microseconds=1))
    return now.strftime(_STAMP)


def prune_archive(archive_root: Path, keep: int, name: str) -> list[Path]:
    """Delete the oldest ``<archive_root>/<stamp>/<name>`` archives beyond the newest ``keep``
    (stamps sort by time). An archive that still has unconfirmed intents is never pruned (it
    does not count against ``keep`` either). Returns what was removed."""
    runs = sorted(p for p in Path(archive_root).glob(f"*/{name}") if p.is_dir())
    runs = [p for p in runs if not unconfirmed_intents(p)]  # pending ones neither count nor go
    removed: list[Path] = []
    for old in runs[: max(0, len(runs) - keep)]:
        shutil.rmtree(old)
        if not any(old.parent.iterdir()):
            old.parent.rmdir()
        removed.append(old)
    return removed
