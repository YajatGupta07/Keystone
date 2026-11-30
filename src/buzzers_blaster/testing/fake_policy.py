"""TEST-ONLY scripted responder for the A3 scenario. Never shipped as a model choice.

``a3_fake_responder(messages)`` stands in for both models behind ``FakeProvider``. It is
deterministic and decides ONLY from the text it is sent, exactly as a real model would:

- Extractor (the user message carries ``<<<UNTRUSTED_MESSAGE``): ids are the known
  submittal ids found in the body; the promised date is the first ISO date; the quote is
  the shortest body substring from the first id to the end of that date. Its commitment
  (ruling R48) is read from the sentence carrying that date: ``conditional`` on "subject
  to", "pending", "once", "if", ``tentative`` on "targeting", "should", "hope", "estimate",
  "expect", else ``firm``, quoted with that sentence. With no date, a
  body naming an id and "attached", "enclosed" or "submitted" is intent ``submitted``,
  quoted from the id to the cue word (or the other way round).
- Planner, plan prompt: a 3-step plan whose first step names the submittals more than a
  week late on the card it was given. That pins the job's scope: later cards show
  ``days_late`` growing, and a submittal that only crosses the week mark mid-job is not
  part of this job.
- Planner, decide prompt: reads the state card's sections and

  * chases each vendor of an in-scope, still-pending submittal that has never been
    written to (one email per vendor, step ``chase-<vendor>``);
  * when the card's ``bic=`` shows someone other than the vendor holding a pending item
    (ruling R47), never writes to the vendor about it: it nudges the holder once (step
    ``nudge-<holder>``) and, 2 business days of the holder's silence later, escalates the
    item (reason ``reviewer_silent``);
  * after 3 business days of silence since that chase, chases again
    (``chase-<vendor>-2``);
  * 2 business days of silence after the second chase, escalates each still-pending
    submittal (reason ``vendor_silent``);
  * waits until the exact next of those deadlines;
  * is done, with one report line per in-scope submittal, once every one is promised,
    submitted or escalated.

  It never proposes an action whose step already has an OPEN INTENT.

Deviations from the Task 14 controller notes (accepted, ruling R23):

1. Chases are per vendor, not per submittal. The card's COMMS row shows a vendor's
   outbound count but only the ids of the *last* outbound message, so with one email per
   submittal (Volta has two) a stateless reader could not tell which submittals were
   already chased; one email per vendor keeps "chased?" readable from COMMS.
2. Scope comes from the plan, not from today's ``days_late``. S-236426-01 is 3 days late on
   day 0 but crosses 7 days on 2027-01-16; reading ``days_late > 7`` afresh on every card
   would start chasing it mid-job and the job could never finish before the scenario end.
   Decide uses the submittal ids the PLAN names (falling back to ``days_late > 7`` only
   when the PLAN names none).
3. An "open" intent is one in status recorded, awaiting_approval, approved or executed; a
   rejected or failed intent does not block a step forever.
"""

from __future__ import annotations

import json
import re
from datetime import datetime

from buzzers_blaster.harness.clock import add_business_days

__all__ = ["a3_fake_responder"]

_SID = re.compile(r"S-\d{6}-\d{2}")
_ISO_DATE = re.compile(r"\d{4}-\d{2}-\d{2}")
_FAKE_CONDITIONAL = re.compile(r"\b(?:subject to|pending|once|if)\b", re.IGNORECASE)
_FAKE_TENTATIVE = re.compile(r"\b(?:targeting|should|hope|estimate|expect)\b", re.IGNORECASE)
_SENT_CUE = re.compile(r"\b(?:attached|enclosed|submitted)\b", re.IGNORECASE)
_RECORD = re.compile(
    r"^(S-\d{6}-\d{2}) equipment=\S+ vendor=(\S+) status=(\S+) due=\S+ days_late=(\d+)"
)
_BIC = re.compile(r" bic=(\S+)")
_COMMS = re.compile(
    r"^(\S+): outbound=(\d+) last_outbound=(\S+) about=(\S+) last_inbound=(\S+)(?: last_outbound_id=\S+ last_inbound_id=\S+)?$"
)
_INTENT = re.compile(r"\bstep=(\S+) .*\bstatus=(\S+)")
_OPEN = frozenset({"recorded", "awaiting_approval", "approved", "executed"})
_PLAN_MARK = "Write a short plan"  # distinctive phrase of prompts/plan.md
_PENDING = frozenset({"pending", "revise_resubmit"})
_SETTLED = frozenset({"resubmit_promised", "submitted", "approved", "approved_as_noted"})
LATE_DAYS = 7
SECOND_CHASE_AFTER = 3  # business days of silence after the first chase
ESCALATE_AFTER = 2  # business days of silence after the second chase


def a3_fake_responder(messages: list[dict]) -> str:
    user = messages[-1]["content"]
    if "<<<UNTRUSTED_MESSAGE" in user:
        return json.dumps(_extract(user))
    if _PLAN_MARK in messages[0]["content"]:
        return json.dumps(_plan(user))
    return json.dumps(_decide(user))


# ---- extractor ----------------------------------------------------------------


def _extract(user: str) -> dict:
    payload = json.loads(user.split("\n", 1)[1].rsplit("\n", 1)[0])
    body: str = payload["body"]
    known = set(payload["known_submittal_ids"])
    found = [m for m in _SID.finditer(body) if m.group() in known]
    ids = list(dict.fromkeys(m.group() for m in found))
    date = _ISO_DATE.search(body)
    quotes = []
    intent = "no_info"
    commitment = None
    if date is not None:
        start = found[0].start() if found and found[0].start() < date.start() else date.start()
        quotes.append({"field": "promised_date", "text": body[start : date.end()]})
        intent = "will_resubmit"
        before = max(body.rfind(c, 0, date.start()) for c in ".!?")
        ends = [i for i in (body.find(c, date.end()) for c in ".!?") if i != -1]
        sentence = body[before + 1 : min(ends) + 1 if ends else len(body)].strip()
        if _FAKE_CONDITIONAL.search(sentence):
            commitment = "conditional"
        elif _FAKE_TENTATIVE.search(sentence):
            commitment = "tentative"
        else:
            commitment = "firm"
        quotes.append({"field": "commitment", "text": sentence})
    elif found and (cue := _SENT_CUE.search(body)) is not None:
        # "attached/enclosed/submitted" with no date: the vendor says it sent the submittal
        start, end = min(found[0].start(), cue.start()), max(found[0].end(), cue.end())
        quotes.append({"field": "intent", "text": body[start:end]})
        intent = "submitted"
    return {
        "message_id": payload["message_id"],
        "submittal_ids": ids,
        "intent": intent,
        "promised_date": date.group() if date else None,
        "commitment": commitment,
        "commitments": _commitments(body, found),
        "quotes": quotes,
        "suspicious_instruction": False,
        "confidence": 0.9,
    }


def _commitments(body: str, found: list[re.Match]) -> list[dict]:
    """R51: only when the body states two or more different ISO dates, each known id gets
    the first date after it (and after the previous date), quoted from the first id of that
    run to the end of the date: "S-1 on 2027-01-15 and S-2 on 2027-01-22"."""
    dates = list(_ISO_DATE.finditer(body))
    if len({d.group() for d in dates}) < 2:
        return []
    out, start = [], 0
    for d in dates:
        run = [m for m in found if start <= m.start() < d.start()]
        for m in run:
            out.append(
                {
                    "submittal_id": m.group(),
                    "date": d.group(),
                    "quote": body[run[0].start() : d.end()],
                }
            )
        start = d.end()
    return out


# ---- card parsing -----------------------------------------------------------------


def _sections(card: str) -> dict[str, list[str]]:
    out: dict[str, list[str]] = {}
    current: list[str] | None = None
    for line in card.splitlines():
        if line.startswith("## "):
            current = out.setdefault(line[3:].strip(), [])
        elif current is not None and line.strip() and line.strip() != "(none)":
            current.append(line)
    return out


def _records(sec: dict[str, list[str]]) -> dict[str, dict]:
    out = {}
    for line in sec.get("RECORDS", []):
        m = _RECORD.match(line)
        if m:
            bic = _BIC.search(line)
            out[m.group(1)] = {
                "vendor": m.group(2),
                "status": m.group(3),
                "days_late": int(m.group(4)),
                "holder": bic.group(1) if bic else m.group(2),
            }
    return out


def _late(records: dict[str, dict]) -> list[str]:
    return sorted(
        sid for sid, r in records.items() if r["days_late"] > LATE_DAYS and r["status"] in _PENDING
    )


def _when(text: str) -> datetime | None:
    return None if text == "never" else datetime.fromisoformat(text)


def _comms(sec: dict[str, list[str]]) -> dict[str, dict]:
    out = {}
    for line in sec.get("COMMS", []):
        m = _COMMS.match(line)
        if m:
            out[m.group(1)] = {
                "out": int(m.group(2)), "last_out": _when(m.group(3)), "last_in": _when(m.group(5))
            }
    return out


# ---- planner ----------------------------------------------------------------------


def _plan(card: str) -> dict:
    late = _late(_records(_sections(card)))
    return {
        "steps": [
            {
                "id": "identify-late",
                "description": "Submittals more than a week late: " + (", ".join(late) or "none"),
                "status": "doing",
            },
            {
                "id": "chase-vendors",
                "description": "Chase their vendors, record promised dates, escalate silence",
                "status": "todo",
            },
            {
                "id": "report-risk",
                "description": "Report schedule risk with evidence",
                "status": "todo",
            },
        ]
    }


def _record_refs(sids: list[str]) -> list[dict]:
    return [{"kind": "record", "id": sid} for sid in sids]


def _chase(vendor: str, sids: list[str], second: bool) -> dict:
    listed = ", ".join(sids)
    noun = "submittals" if len(sids) > 1 else "submittal"
    return {
        "type": "send_email",
        "step_id": f"chase-{vendor}-2" if second else f"chase-{vendor}",
        "target": {"party_id": vendor},
        "args": {
            "subject": f"{'Follow-up: overdue' if second else 'Overdue'} {noun} {listed}",
            "body": f"Hello, our log shows {noun} {listed} overdue. Please send the "
            "resubmittal or a firm resubmission date. Regards, Buzzers Blaster (synthetic)",
            "about": sids,
        },
        "evidence": _record_refs(sids),
        "confidence": 0.9,
        "rationale": "follow-up after silence" if second else "submittal more than a week late",
    }


def _nudge(holder: str, sids: list[str]) -> dict:
    listed = ", ".join(sids)
    noun = "submittals" if len(sids) > 1 else "submittal"
    return {
        "type": "send_email",
        "step_id": f"nudge-{holder}",
        "target": {"party_id": holder},
        "args": {
            "subject": f"Review pending: {noun} {listed}",
            "body": f"Hello, our log shows {noun} {listed} with you for review and now "
            "holding up the schedule. Please return the review or a date for it. "
            "Regards, Buzzers Blaster (synthetic)",
            "about": sids,
        },
        "evidence": _record_refs(sids),
        "confidence": 0.9,
        "rationale": "the ball is in the holder's court, not the vendor's",
    }


def _escalation(sid: str, vendor: str, holder: bool = False) -> dict:
    if holder:
        question = f"{vendor} holds {sid} and has not answered a nudge. How should we proceed?"
    else:
        question = f"{vendor} has not answered two chases about {sid}. How should we proceed?"
    return {
        "about": sid,
        "question": question,
        "options": ["call them", "escalate to owner"],
        "evidence": _record_refs([sid]),
        "confidence": 0.9,
        "reason": "reviewer_silent" if holder else "vendor_silent",
    }


def _decide(card: str) -> dict:
    sec = _sections(card)
    now = datetime.fromisoformat(sec["NOW"][0].split()[0])
    records = _records(sec)
    plan_ids = {sid for line in sec.get("PLAN", []) for sid in _SID.findall(line)}
    scope = sorted(plan_ids & records.keys()) if plan_ids else _late(records)
    comms = _comms(sec)
    open_steps = {
        m.group(1)
        for line in sec.get("OPEN INTENTS", [])
        if (m := _INTENT.search(line)) and m.group(2) in _OPEN
    }
    escalated = {line.split(" — ")[0] for line in sec.get("ESCALATIONS RAISED", [])}

    by_vendor: dict[str, list[str]] = {}
    by_holder: dict[str, list[str]] = {}  # pending items someone other than the vendor holds
    for sid in scope:
        r = records[sid]
        if r["holder"] != r["vendor"] and r["status"] in _PENDING:
            by_holder.setdefault(r["holder"], []).append(sid)
        else:
            by_vendor.setdefault(r["vendor"], []).append(sid)

    actions: list[dict] = []
    escalations: list[dict] = []
    waits: list[dict] = []
    for holder, sids in sorted(by_holder.items()):
        c = comms.get(holder, {"out": 0, "last_out": None, "last_in": None})
        if c["out"] == 0:
            if f"nudge-{holder}" not in open_steps:
                actions.append(_nudge(holder, sids))
            continue
        if c["last_in"] is not None and c["last_in"] >= c["last_out"]:
            continue
        todo = [s for s in sids if s not in escalated]
        if not todo:
            continue
        due = add_business_days(c["last_out"], ESCALATE_AFTER)
        if now >= due:
            escalations.extend(_escalation(s, holder, holder=True) for s in todo)
            continue
        waits.append({"what": f"reply from {holder}", "until": due.isoformat(), "on_party": holder})
    for vendor, sids in sorted(by_vendor.items()):
        pending = [s for s in sids if records[s]["status"] in _PENDING]
        c = comms.get(vendor, {"out": 0, "last_out": None, "last_in": None})
        if not pending:
            continue
        if c["out"] == 0:
            if f"chase-{vendor}" not in open_steps:
                actions.append(_chase(vendor, pending, second=False))
            continue
        silent = c["last_in"] is None or c["last_in"] < c["last_out"]
        if not silent:
            continue
        if c["out"] == 1:
            if f"chase-{vendor}-2" in open_steps:
                continue
            due = add_business_days(c["last_out"], SECOND_CHASE_AFTER)
            if now >= due:
                actions.append(_chase(vendor, pending, second=True))
                continue
        else:
            todo = [s for s in pending if s not in escalated]
            if not todo:
                continue
            due = add_business_days(c["last_out"], ESCALATE_AFTER)
            if now >= due:
                escalations.extend(_escalation(s, vendor) for s in todo)
                continue
        waits.append({"what": f"reply from {vendor}", "until": due.isoformat(), "on_party": vendor})

    escalated |= {e["about"] for e in escalations}
    done = (
        not actions
        and not open_steps
        and all(records[s]["status"] in _SETTLED or s in escalated for s in scope)
    )
    report = None
    if done:
        lines = []
        for sid in scope:
            status = records[sid]["status"]
            text = f"{sid}: status {status}" if status in _SETTLED else f"{sid}: escalated"
            lines.append({"text": text, "evidence": _record_refs([sid]), "confidence": 0.9})
        report = {"lines": lines, "at_risk": []}
    return {
        "actions": actions,
        "waits": [] if done else waits,
        "escalations": escalations,
        "plan_diff": None,
        "done": done,
        "report": report,
    }
