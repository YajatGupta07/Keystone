"""Read-only audit export of a run: ledger events, approvals (with approver) and the messages
Keystone sent, as JSON lines or CSV. Both databases are opened read-only."""

from __future__ import annotations

import csv
import json
from pathlib import Path

from keystone_agent.story import RunMissing, _ro

__all__ = ["CSV_FIELDS", "export_run", "records_for"]

CSV_FIELDS = ["record", "job_id", "seq", "time", "kind", "key", "approval_id", "approver",
              "decision", "to_party", "subject", "detail"]


def records_for(run_dir: Path) -> list[dict]:
    run_dir = Path(run_dir)
    led, wld = _ro(run_dir / "ledger.db"), None
    try:
        wld = _ro(run_dir / "world.db")
        events = [
            {"record": "ledger_event", "seq": s, "job_id": j, "sim_time": t, "wall_time": w,
             "kind": k, "payload": json.loads(p)}
            for s, j, t, w, k, p in led.execute(
                "select seq, job_id, sim_time, wall_time, kind, payload from ledger_events "
                "where branch_id='main' order by seq")
        ]
        sent = [json.loads(p).get("message", {}) for (p,) in wld.execute(
            "select payload from world_events where kind='message_delivered' order by rowid")]
    except Exception as err:  # sqlite3.Error, ValueError: not a readable run
        raise RunMissing(f"{run_dir} does not hold a readable ledger.db/world.db ({err})") from err
    finally:
        led.close()
        if wld is not None:
            wld.close()

    approvals: dict[str, dict] = {}
    by_key: dict[str, dict] = {}
    action_of = {e["payload"]["key"]: e["payload"].get("action", {}).get("type")
                 for e in events if e["kind"] == "intent"}
    for e in events:
        p = e["payload"]
        if e["kind"] == "approval_requested":
            a = approvals[p["approval_id"]] = {
                "record": "approval", "approval_id": p["approval_id"], "job_id": e["job_id"],
                "key": p.get("key"), "action_type": action_of.get(p.get("key")),
                "requested_seq": e["seq"], "requested_at": e["sim_time"],
                "decision": "pending", "approver": None, "decided_seq": None,
                "decided_at": None, "note": None}
            by_key[p.get("key")] = a
        elif e["kind"] in ("approval_granted", "approval_denied") and p["approval_id"] in approvals:
            approvals[p["approval_id"]].update(
                decision="granted" if e["kind"] == "approval_granted" else "denied",
                approver=p.get("by"), claimed_by=p.get("claimed_by"), decided_seq=e["seq"], decided_at=e["sim_time"],
                note=p.get("note"))
    outbound = [
        {"record": "outbound_message", "message_id": m["id"], "channel": m.get("channel"),
         "to_party": m.get("to_party"), "sent_at": m.get("sent_at"), "subject": m.get("subject"),
         "body": m.get("body"), "idempotency_key": m.get("idempotency_key"),
         "approver": (by_key.get(m.get("idempotency_key")) or {}).get("approver")}
        for m in sent if m.get("from_party") == "KEYSTONE"
    ]
    try:
        shadow = bool(json.loads((run_dir / "run.json").read_text()).get("shadow"))
    except (OSError, ValueError):
        shadow = False
    head = [{"record": "run", "shadow": True, "label": "SHADOW: nothing was sent"}] if shadow else []
    return head + events + list(approvals.values()) + outbound


def _flat(rec: dict) -> dict:
    """One CSV row: the shared columns, everything else as JSON in ``detail``."""
    time = rec.get("sim_time") or rec.get("requested_at") or rec.get("sent_at")
    row = {"record": rec["record"], "job_id": rec.get("job_id"), "seq": rec.get("seq"),
           "time": time, "kind": rec.get("kind") or rec.get("action_type"),
           "key": rec.get("key") or rec.get("idempotency_key"),
           "approval_id": rec.get("approval_id"), "approver": rec.get("approver"),
           "decision": rec.get("decision"), "to_party": rec.get("to_party"),
           "subject": rec.get("subject"), "detail": json.dumps(rec, sort_keys=True, default=str)}
    # a spreadsheet would run a cell that starts with = + - @ (or tab/CR) as a formula
    return {k: "'" + v if isinstance(v, str) and v and v[0] in "=+-@\t\r" else v
            for k, v in row.items()}


def export_run(run_dir: Path, fmt: str, out: Path) -> int:
    """Write the run's records to ``out``; returns how many."""
    records = records_for(run_dir)
    out.parent.mkdir(parents=True, exist_ok=True)
    with out.open("w", encoding="utf-8", newline="") as f:
        if fmt == "jsonl":
            f.writelines(json.dumps(r, sort_keys=True, default=str) + "\n" for r in records)
        else:
            w = csv.DictWriter(f, CSV_FIELDS)
            w.writeheader()
            w.writerows(_flat(r) for r in records)
    return len(records)
