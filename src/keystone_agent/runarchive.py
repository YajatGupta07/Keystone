"""Archive a finished run directory instead of deleting it: the ledger is the audit trail."""

from __future__ import annotations

import json
import shutil
import sqlite3
from datetime import UTC, datetime
from pathlib import Path

__all__ = ["archive_run", "prune_archive", "unconfirmed_intents"]

_RUN_FILES = ("ledger.db", "world.db", "run.json", "sim_state.json")
_OPEN = ("awaiting_approval", "approved", "executed")  # asked or sent, never confirmed


def unconfirmed_intents(run_dir: Path) -> list[str]:
    """Keys of intents in ``run_dir``'s ledger that are neither confirmed nor closed. Opened
    read-only, so inspecting an old run never changes it."""
    from keystone_agent.runtime.ledger import LedgerEvent
    from keystone_agent.runtime.state import fold

    db = Path(run_dir) / "ledger.db"
    if not db.is_file():
        return []
    conn = sqlite3.connect(f"{db.resolve().as_uri()}?mode=ro", uri=True)
    try:
        rows = conn.execute(
            "SELECT seq, branch_id, job_id, sim_time, wall_time, kind, payload, parent_seq"
            " FROM ledger_events WHERE branch_id = 'main' ORDER BY seq"
        ).fetchall()
    except sqlite3.DatabaseError:
        return []  # not a ledger we can read; archiving keeps it whole anyway
    finally:
        conn.close()
    by_job: dict[str, list[LedgerEvent]] = {}
    for seq, branch, job, sim, wall, kind, payload, parent in rows:
        by_job.setdefault(job, []).append(LedgerEvent.model_validate({
            "seq": seq, "branch_id": branch, "job_id": job, "sim_time": sim,
            "wall_time": wall, "kind": kind, "payload": json.loads(payload), "parent_seq": parent,
        }))
    return [
        key for events in by_job.values() for key, rec in fold(events).intents.items()
        if rec.status in _OPEN
    ]


def archive_run(run_dir: Path, force: bool = False, keep: int | None = None) -> Path | None:
    """Move an existing run to ``<parent>/archive/<UTC timestamp>/<name>``; return the new
    path, or None when there was no run. Afterwards older archives of the same name beyond the newest
    ``keep`` (default: config ``archive_keep``) are pruned. Raises ``ValueError`` when the old run still has
    unconfirmed outbox intents, unless ``force``."""
    run_dir = Path(run_dir)
    if not any((run_dir / n).exists() for n in _RUN_FILES):
        return None
    pending = unconfirmed_intents(run_dir)
    if pending and not force:
        raise ValueError(
            f"the previous run in {run_dir} has {len(pending)} unconfirmed outbox intent(s) "
            f"({', '.join(pending[:3])}{'...' if len(pending) > 3 else ''}); finish or reject "
            "them, or pass --force to archive it anyway"
        )
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%S%fZ")
    dest = run_dir.parent / "archive" / stamp / run_dir.name
    dest.parent.mkdir(parents=True, exist_ok=True)
    shutil.move(str(run_dir), str(dest))
    if keep is None:
        from keystone_agent.config import load_config  # local: config reads keystone.toml

        keep = load_config().archive_keep
    prune_archive(dest.parent.parent, keep, run_dir.name)
    return dest


def prune_archive(archive_root: Path, keep: int, name: str) -> list[Path]:
    """Delete the oldest ``<archive_root>/<stamp>/<name>`` archives beyond the newest ``keep``
    (stamps sort by time). An archive that still has unconfirmed intents is never pruned (it
    does not count against ``keep`` either). Returns what was removed."""
    runs = sorted(p for p in Path(archive_root).glob(f"*/{name}") if p.is_dir())
    removed: list[Path] = []
    for old in runs[: max(0, len(runs) - keep)]:
        if unconfirmed_intents(old):
            continue
        shutil.rmtree(old)
        if not any(old.parent.iterdir()):
            old.parent.rmdir()
        removed.append(old)
    return removed
