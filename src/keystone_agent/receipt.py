"""``keystone receipt``: re-check a run from its own two databases and count what it did.

Nothing here trusts the agent. Every message Keystone sent is compared, word for word, with the
action in the ledger and with the hash a person was shown when they approved it, and every send
in the ledger must still have its message. The seal is one
hash over the ledger and the world log up to a point, so a receipt kept elsewhere shows later if
anyone changed that history. It does not prove who a person is, and a receipt that sits next to
the databases can be rewritten together with them.
"""

from __future__ import annotations

import hashlib
import json
import sqlite3
import tempfile
from datetime import date, datetime
from pathlib import Path

from keystone_agent.harness.invariants import check_invariants
from keystone_agent.runtime.decisions import Action
from keystone_agent.runtime.freshness import action_digest
from keystone_agent.runtime.gate import INTERNAL_ROLES
from keystone_agent.runtime.ledger import Ledger
from keystone_agent.specialists.cpm import compute, submittal_schedule_risk
from keystone_agent.story import RunMissing, _ro
from keystone_agent.world.models import Activity, Submittal
from keystone_agent.world.service import AGENT_ID
from keystone_agent.world.store import WorldStore

__all__ = ["check_receipt", "receipt"]

_LOGS = {"ledger": "select seq, job_id, sim_time, wall_time, kind, payload, parent_seq from ledger_events",
         "world": "select seq, sim_time, kind, payload, cause from world_events"}


def _snapshot(run_dir: Path, tmp: Path) -> None:
    """Copies of both databases from one moment: the run's data is never changed, and a send that
    lands between the two copies is not mistaken for a problem."""
    for _ in range(20):
        _copy(run_dir, tmp)
        if _last(run_dir) == _last(tmp):
            return
    raise RunMissing(f"{run_dir} is busy; try again when Keystone stops")


def _last(folder: Path) -> int:
    db = _ro(folder / "ledger.db")
    try:
        return db.execute("select count(*) from ledger_events").fetchone()[0]
    finally:
        db.close()


def _copy(run_dir: Path, tmp: Path) -> None:
    for name in _LOGS:
        src = _ro(run_dir / f"{name}.db")
        dst = sqlite3.connect(tmp / f"{name}.db")
        try:
            src.backup(dst)
        except sqlite3.Error as err:
            raise RunMissing(f"{run_dir} does not hold a readable {name}.db ({err})") from err
        finally:
            dst.close()
            src.close()


def _seal(folder: Path, upto: dict[str, int] | None = None) -> dict:
    out: dict = {"upto": {}}
    digest = hashlib.sha256()
    for name, sql in _LOGS.items():
        db = _ro(folder / f"{name}.db")
        try:
            last = (upto or {}).get(name)
            rows = db.execute(f"{sql} where branch_id='main' and (? is null or seq <= ?) order by seq",
                              (last, last)).fetchall()
        finally:
            db.close()
        digest.update(json.dumps([name, rows], ensure_ascii=False, separators=(",", ":")).encode())
        out["upto"][name] = rows[-1][0] if rows else 0
    return out | {"sha256": digest.hexdigest()}


def _days_late(world: WorldStore, day0: date) -> dict[str, int]:
    """Open submittals whose vendor date misses the schedule, and by how many days."""
    activities = [Activity.model_validate(a) for a in world.query("activity")]
    subs = [s for s in (Submittal.model_validate(d) for d in world.query("submittal")) if s.status not in ("approved", "approved_as_noted")]
    if not activities or not subs:
        return {}
    return {r.submittal_id: -r.margin_days
            for r in submittal_schedule_risk(subs, compute(activities), day0, {}) if r.at_risk}


def _is_shadow(run_dir: Path) -> bool:
    try:
        return bool(json.loads((run_dir / "run.json").read_text()).get("shadow"))
    except (OSError, ValueError):
        return False


def receipt(run_dir: Path) -> dict:
    """The receipt of ``run_dir`` as plain data: ``ok``, ``checks``, ``did`` and ``seal``."""
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        folder = Path(tmp)
        _snapshot(Path(run_dir), folder)
        seal = _seal(folder)
        db = _ro(folder / "world.db")
        delivered = {m["id"]: m for (p,) in db.execute(
            "select payload from world_events where kind='message_delivered'") if (m := json.loads(p)["message"])}
        db.close()
        ledger, world = Ledger(folder / "ledger.db"), WorldStore(folder / "world.db")
        try:
            return _receipt(ledger, world, delivered) | {
                "seal": seal, "shadow": _is_shadow(Path(run_dir))}
        finally:
            ledger.close()
            world.close()


def _receipt(ledger: Ledger, world: WorldStore, delivered: dict[str, dict]) -> dict:
    events = ledger.events()
    parties = {p["id"]: p for p in world.query("party")}
    messages = world.query("message")
    ours = [m for m in messages if m["from_party"] == AGENT_ID]
    inside = {p for p, d in parties.items() if d["role"] in INTERNAL_ROLES}

    intents: dict[str, list] = {}
    asked: dict[str, list] = {}
    granted: dict[str, object] = {}
    key_of: dict[str, str] = {}
    done: dict[str, None] = {}
    drafted: set[str] = set()  # shadow run: kept as a draft, never sent, so no world message
    for e in events:
        p = e.payload
        if e.kind == "intent":
            intents.setdefault(p["key"], []).append(e)
        elif e.kind == "approval_requested":
            key_of[p["approval_id"]] = p["key"]
            asked.setdefault(p["key"], []).append(e)
        elif e.kind == "approval_granted":
            granted[key_of.get(p["approval_id"], "")] = e
        elif e.kind in ("effect_executed", "effect_confirmed"):
            if (p.get("result") or {}).get("shadow"):
                drafted.add(p["key"])
            elif p["key"] not in drafted:
                done[p["key"]] = None

    have = {m.get("idempotency_key") for m in ours}
    changed = [f"{key[:8]}: sent, but the message is gone" for key in done
               if key not in have and intents.get(key)
               and intents[key][-1].payload["action"]["type"] in ("send_email", "issue_po", "post_team_update")]
    for m in ours:
        key = m.get("idempotency_key") or ""
        if not intents.get(key):
            changed.append(f"{m['id']}: no recorded action")
            continue
        log = delivered.get(m["id"], {})
        if any(m.get(k) != log.get(k) for k in ("to_party", "subject", "body", "sent_at", "idempotency_key")):
            changed.append(f"{m['id']}: not as it was delivered")
        action = Action.model_validate(intents[key][-1].payload["action"])
        text = ("text",) if action.type == "post_team_update" else ("subject", "body")
        if (m["to_party"], *(m[k.replace("text", "body")] for k in text)) != (
                action.target.get("party_id"), *(action.args.get(k) for k in text)):
            changed.append(f"{m['id']}: not the recorded text")
        yes = granted.get(key)
        if yes is not None:
            shown = [a for a in asked[key] if a.seq < yes.seq]
            if not shown or (shown[-1].payload.get("fresh") or {}).get("digest") != action_digest(action):
                changed.append(f"{m['id']}: not the text that was approved")

    wrong = check_invariants(ledger, world).violations
    found = lambda *names: [v for v in wrong if v.startswith(names)]
    twice = found("duplicate_")
    unasked = found("unapproved_tier2_effect", "untraced_external_effect")
    quotes = found("unverified_quote", "unresolved_report_ref", "report_line_without_evidence")
    rest = [v for v in wrong if v not in (*twice, *unasked, *quotes)]
    checks = [
        {"check": "Every message sent is word for word what was approved", "problems": changed},
        {"check": "Nothing left without the approval it needed", "problems": unasked},
        {"check": "Nothing was sent or ordered twice", "problems": twice},
        {"check": "Every line of the report points at a real record or quote", "problems": quotes},
        {"check": "Every other rule held", "problems": rest},
    ]
    deciders = sorted({str(e.payload.get("by") or "unnamed") for e in granted.values()})
    first, last = events[0].sim_time if events else None, events[-1].sim_time if events else None
    late = _days_late(world, first.date()) if first else {}
    return {
        "ok": not any(c["problems"] for c in checks),
        "checks": checks,
        "did": {
            "shadow_drafts": len(drafted),
            "messages_sent_outside": sum(m["to_party"] not in inside for m in ours),
            "messages_read": sum(m["to_party"] == AGENT_ID for m in messages),
            "contacts_written_to": len({m["to_party"] for m in ours} - inside),
            "approvals": len(granted), "approved_by": deciders,
            "questions_for_a_person": sum(e.kind == "escalation" for e in events),
            "restarts_survived": sum(e.kind == "wake" and e.payload.get("reason") == "restart" for e in events),
            "held_from": first.isoformat() if isinstance(first, datetime) else None,
            "held_to": last.isoformat() if isinstance(last, datetime) else None,
            "days_late_by_submittal": late,
        },
    }


def check_receipt(run_dir: Path, kept: dict) -> bool:
    """True when the run's history up to the kept receipt is still exactly the same."""
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        _snapshot(Path(run_dir), Path(tmp))
        return _seal(Path(tmp), kept["seal"]["upto"])["sha256"] == kept["seal"]["sha256"]
