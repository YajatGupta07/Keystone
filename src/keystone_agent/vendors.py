"""Vendor reliability from what the runs recorded: counts, never an invented 0-100 score.

Read-only. For each vendor party it reads one or more run directories (ledger + world) and
reports chases, replies, reply time, promises kept or slipped, silence escalations and
bank-change flags. Every number comes with the refs it was counted from
(``<run>:ledger:<seq>``, ``<run>:message:<id>``), so a judge can open the ledger and check.

Rules, stated once:
- chases sent: ``send_email`` intents to the vendor that name submittals (``about``) and were
  executed for real. In a shadow run they are counted as ``chases_drafted`` instead.
- reply time: plain hours (not business hours) from a sent chase to the vendor's next message
  in the same thread (else the vendor's next message at all); a chase is matched once.
- promise: an applied ``update_record`` of a submittal's ``promised_date`` from the vendor's
  message. A later, different recorded date for the same submittal means the earlier one
  ``slipped``. The last promise is ``kept`` if the submittal was recorded submitted/approved on
  or before the promised date, ``slipped`` if recorded after it, else ``unknown``.
- label: ``unresponsive`` (2+ chases sent, no reply), else ``watch`` (any slip, silence
  escalation or bank-change flag), else ``reliable`` (2+ promises kept, no slip), else
  ``insufficient data``.
"""

from __future__ import annotations

import json
import statistics
from datetime import date, datetime
from pathlib import Path

from keystone_agent.story import load_run

AGENT = "KEYSTONE"
DONE = ("submitted", "approved", "approved_as_noted")
SILENCE = ("item_silent",)


def median(xs: list[float]) -> float | None:
    return statistics.median(xs) if xs else None


def judge_promises(promises: list[dict], deliveries: dict[str, list[tuple[datetime, str]]]) -> list[dict]:
    """``promises``: {submittal, date, at, ref}. ``deliveries``: submittal -> [(when, ref)].
    Returns each promise with ``outcome`` (kept / slipped / unknown) and the ``evidence`` refs."""
    out = []
    for p in promises:
        later = [q for q in promises if q["submittal"] == p["submittal"]
                 and q["at"] > p["at"] and q["date"] != p["date"]]
        done = [d for d in deliveries.get(p["submittal"], []) if d[0] >= p["at"]]
        if later:
            outcome, ev = "slipped", [min(later, key=lambda q: q["at"])["ref"]]
        elif done:
            when, ref = min(done)
            outcome, ev = ("kept" if when.date() <= p["date"] else "slipped"), [ref]
        else:
            outcome, ev = "unknown", []
        out.append({**p, "outcome": outcome, "evidence": ev})
    return out


def label_for(chases_sent: int, replies: int, kept: int, slipped: int, silence: int, bank: int) -> str:
    if chases_sent >= 2 and replies == 0:
        return "unresponsive"
    if slipped or silence or bank:
        return "watch"
    if kept >= 2:
        return "reliable"
    return "insufficient data"


def _hours(a: datetime, b: datetime) -> float:
    return round((b - a).total_seconds() / 3600, 2)


def _scan(run_dir: Path, vendors: dict[str, dict]) -> None:
    data = load_run(run_dir)
    run = run_dir.name
    ref = lambda seq: f"{run}:ledger:{seq}"
    parties, events = data["parties"], data["events"]
    for pid, p in parties.items():
        if p.get("role") == "vendor":
            vendors.setdefault(pid, {"vendor": pid, "org": p.get("org"), "chases_sent": [],
                                     "chases_drafted": [], "replies": [], "reply_hours": [],
                                     "promises": [], "silence": [], "bank": []})
    intents = {e["payload"]["key"]: e for e in events if e["kind"] == "intent"}
    executed = {e["payload"]["key"]: e for e in events if e["kind"] == "effect_executed"}
    sub_vendor: dict[str, str] = {}
    submittals = {}
    # a submittal's vendor: the world record (read through the run's messages is not enough)
    from keystone_agent.story import _ro
    wld = _ro(run_dir / "world.db")
    try:
        for i, d in wld.execute("select id, data from entities where entity='submittal'"):
            submittals[i] = json.loads(d)
            sub_vendor[i] = submittals[i].get("vendor_id")
    finally:
        wld.close()
    chase_msgs: list[tuple[datetime, str, str, str]] = []  # (sent_at, vendor, thread, ref)
    deliveries: dict[str, list[tuple[datetime, str]]] = {}
    promises: dict[str, list[dict]] = {}
    for key, it in intents.items():
        a, ex = it["payload"]["action"], executed.get(key)
        if ex is None:
            continue
        at, r = datetime.fromisoformat(ex["sim_time"]), ex["payload"].get("result") or {}
        if a["type"] == "send_email":
            v = a["target"].get("party_id")
            chase = (v in vendors and a["args"].get("about")
                     and not a["step_id"].startswith(("callback-", "ack-")))
            if chase and r.get("shadow"):
                vendors[v]["chases_drafted"].append(ref(ex["seq"]))
            elif chase:
                vendors[v]["chases_sent"].append(ref(ex["seq"]))
                chase_msgs.append((at, v, (data["messages"].get(r.get("message_id")) or {}).get(
                    "thread_id", ""), ref(ex["seq"])))
        elif a["type"] == "update_record":
            patch, sid = a["args"].get("patch") or {}, a["target"].get("id")
            if a["target"].get("entity") == "submittal":
                v = sub_vendor.get(sid)
                if patch.get("promised_date") and v in vendors:
                    promises.setdefault(v, []).append(
                        {"submittal": sid, "date": date.fromisoformat(str(patch["promised_date"])),
                         "at": at, "ref": ref(ex["seq"])})
                if patch.get("status") in DONE:
                    deliveries.setdefault(sid, []).append((at, ref(ex["seq"])))
    for e in events:
        if e["kind"] != "escalation":
            continue
        x = e["payload"]["escalation"]
        v = x["about"] if x["about"] in vendors else sub_vendor.get(x["about"])
        if v in vendors and x["reason"] in SILENCE:
            vendors[v]["silence"].append(f"{run}:E-{e['seq']}")
        elif x["about"] in vendors and x["reason"].startswith("fraud_guard:bank_change"):
            vendors[x["about"]]["bank"].append(f"{run}:E-{e['seq']}")
    msgs = sorted(data["messages"].values(), key=lambda m: m["sent_at"])
    used: set[str] = set()
    for m in msgs:
        v = m["from_party"]
        if v not in vendors or m["to_party"] != AGENT:
            continue
        when = datetime.fromisoformat(str(m["sent_at"]))
        vendors[v]["replies"].append(f"{run}:message:{m['id']}")
        prior = [c for c in chase_msgs if c[1] == v and c[0] <= when and c[3] not in used]
        same = [c for c in prior if c[2] and c[2] == m["thread_id"]]
        pick = max(same or prior, default=None)
        if pick:
            used.add(pick[3])
            vendors[v]["reply_hours"].append(_hours(pick[0], when))
    for v, ps in promises.items():
        vendors[v]["promises"] += judge_promises(ps, deliveries)


def vendor_scores(run_dirs: list[Path]) -> dict:
    vendors: dict[str, dict] = {}
    for d in run_dirs:
        _scan(Path(d), vendors)
    rows = []
    for v in sorted(vendors):
        x = vendors[v]
        ps = x["promises"]
        kept = [p for p in ps if p["outcome"] == "kept"]
        slipped = [p for p in ps if p["outcome"] == "slipped"]
        row = {
            "vendor": v, "org": x["org"],
            "chases_sent": len(x["chases_sent"]), "chases_drafted": len(x["chases_drafted"]),
            "replies_received": len(x["replies"]),
            "median_reply_hours": median(x["reply_hours"]),
            "reply_time_basis": "plain hours (not business hours), chase to next reply",
            "promises_recorded": len(ps), "promises_kept": len(kept),
            "promises_slipped": len(slipped), "promises_unknown": len(ps) - len(kept) - len(slipped),
            "silence_escalations": len(x["silence"]), "bank_change_flags": len(x["bank"]),
            "refs": {"chases_sent": x["chases_sent"], "chases_drafted": x["chases_drafted"],
                     "replies": x["replies"], "silence_escalations": x["silence"],
                     "bank_change_flags": x["bank"],
                     "promises": [{"submittal": p["submittal"], "date": p["date"].isoformat(),
                                   "outcome": p["outcome"], "ref": p["ref"],
                                   "evidence": p["evidence"]} for p in ps]},
        }
        row["label"] = label_for(row["chases_sent"], row["replies_received"], row["promises_kept"],
                                 row["promises_slipped"], row["silence_escalations"],
                                 row["bank_change_flags"])
        rows.append(row)
    return {"runs": [str(d) for d in run_dirs], "vendors": rows,
            "label_rule": "unresponsive: 2+ chases sent, no reply. watch: any slipped promise, "
                          "silence escalation or bank-change flag. reliable: 2+ promises kept, none "
                          "slipped. else insufficient data. No numeric score is computed."}


def render_text(rep: dict) -> str:
    out = []
    for r in rep["vendors"]:
        med = "n/a" if r["median_reply_hours"] is None else f"{r['median_reply_hours']} h"
        out.append(f"{r['vendor']} ({r['org']}): {r['label']}\n"
                   f"  chases sent {r['chases_sent']} (drafted in shadow {r['chases_drafted']}), "
                   f"replies {r['replies_received']}, median reply {med}\n"
                   f"  promises {r['promises_recorded']}: kept {r['promises_kept']}, slipped "
                   f"{r['promises_slipped']}, unknown {r['promises_unknown']}\n"
                   f"  silence escalations {r['silence_escalations']}, bank-change flags "
                   f"{r['bank_change_flags']}")
    return "\n".join(out) + f"\nlabel rule: {rep['label_rule']}"
