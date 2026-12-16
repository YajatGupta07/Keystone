"""``keystone shadow-report``: what a shadow run WOULD have done, from its ledger and world only.

A shadow run (``--shadow``) sends nothing: every email, post, invite or PO is kept as a draft in
the ledger (``effect_executed`` with ``result.shadow``). This reads those drafts, the
escalations and each submittal's due date, and groups them per submittal. Every line carries
the ledger reference it came from. No savings or risk figures are projected: only what is
recorded (when the first chase would have gone, how late the item was by its due date then).
"""

from __future__ import annotations

import json
from datetime import date, datetime
from pathlib import Path

from keystone_agent.story import RunMissing, load_run

LABEL = "SHADOW: nothing was sent"


def _day(iso: str) -> date:
    return datetime.fromisoformat(iso).date()


def shadow_report(run_dir: Path) -> dict:
    data = load_run(Path(run_dir))
    if not data["shadow"]:
        raise RunMissing(f"{run_dir} is not a shadow run (start it with --shadow)")
    from keystone_agent.story import _ro

    wld = _ro(Path(run_dir) / "world.db")
    try:
        subs = {i: json.loads(d) for i, d in wld.execute(
            "select id, data from entities where entity='submittal'")}
    finally:
        wld.close()
    items: dict[str, dict] = {}

    def item(sid: str) -> dict:
        return items.setdefault(sid, {"submittal": sid, "due": (subs.get(sid) or {}).get("due"),
                                      "first_chase_at": None, "days_late_at_first_chase": None,
                                      "drafts": [], "escalations": []})

    approved: dict[str, str] = {}
    for ev in data["events"]:
        p = ev["payload"]
        if ev["kind"] == "approval_granted":
            approved[p.get("approval_id", "")] = p.get("by", "")
        elif ev["kind"] == "effect_executed" and (p.get("result") or {}).get("shadow"):
            r = p["result"]
            draft = {"ref": f"AP-{p['key'][:10]}", "ledger_seq": ev["seq"], "type": r["type"],
                     "to": r["target"].get("party_id") or r["args"].get("attendees"),
                     "subject": r["subject"], "body": r["body"], "evidence": r["evidence"],
                     "would_send_at": r["would_send_at"]}
            for sid in r["about"] or ["(no submittal named)"]:
                it = item(sid)
                it["drafts"].append(draft)
                if r["type"] == "send_email" and it["first_chase_at"] is None:
                    it["first_chase_at"] = r["would_send_at"]
        elif ev["kind"] == "escalation":
            x = p["escalation"]
            item(x["about"])["escalations"].append({
                "ref": f"E-{ev['seq']}", "reason": x["reason"], "question": x["question"],
                "evidence": x["evidence"], "at": ev["sim_time"]})
    for it in items.values():
        if it["first_chase_at"] and it["due"]:
            it["days_late_at_first_chase"] = (_day(it["first_chase_at"]) - date.fromisoformat(it["due"])).days
    rows = sorted(items.values(), key=lambda i: (i["first_chase_at"] or "~", i["submittal"]))
    return {"label": LABEL, "run_dir": str(run_dir), "items": rows,
            "totals": {"submittals": len(rows),
                       "drafts": len({d["ledger_seq"] for i in rows for d in i["drafts"]}),
                       "escalations": sum(len(i["escalations"]) for i in rows),
                       "auto_approvals": len(approved)}}


def render_markdown(rep: dict) -> str:
    t = rep["totals"]
    intro = (f"# Shadow report\n\n**{LABEL}.** Everything below is a draft Keystone kept to itself; "
             "times are the run's clock. Figures are only what the ledger and world record.\n")
    out = [intro,
           f"{t['submittals']} item(s), {t['drafts']} draft(s), {t['escalations']} escalation(s).\n"]
    for i in rep["items"]:
        late = i["days_late_at_first_chase"]
        when = (f"first chase would have gone {i['first_chase_at']}; due {i['due']}, "
                + (f"{late} day(s) late then" if late is not None and late > 0
                   else f"not yet late then ({-late} day(s) before due)" if late is not None
                   else "no due date on record")) if i["first_chase_at"] else "no chase drafted"
        out.append(f"## {i['submittal']}\n\n{when}.\n")
        for d in i["drafts"]:
            ev = ", ".join(f"{e['kind']}:{e['id']}" for e in d["evidence"]) or "none"
            out.append(f"- Would send {d['type']} to {d['to']} at {d['would_send_at']} "
                       f"[{d['ref']}]: \"{d['subject']}\"\n  evidence: {ev}\n"
                       f"  > " + str(d["body"]).replace("\n", "\n  > ") + "\n")
        for x in i["escalations"]:
            ev = ", ".join(f"{e['kind']}:{e['id']}" for e in x["evidence"]) or "none"
            out.append(f"- Would escalate [{x['ref']}] ({x['reason']}): {x['question']} "
                       f"(evidence: {ev})\n")
    return "\n".join(out)
