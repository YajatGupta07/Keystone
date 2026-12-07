"""Scenario checkpoints: did the run reach the outcomes the scenario expects?

Each checkpoint is named ``<kind>:<compact sorted JSON of its data>``; every
``expected_escalations`` item adds ``expected_escalation:<about>`` (an escalation about
that id raised no later than its ``by`` offset). ``score`` is passed / total, 1.0 when
there is nothing to check.

Escalation checkpoints count only real escalations (ruling R24e): one whose reason
starts with ``gate:`` (a blocked action) or is ``llm_output_invalid`` or ``effect_failed``
does not show the agent escalated the issue. ``escalation_about`` also takes an optional ``reason`` that
matches exactly or as a ``reason:`` prefix (R58).

``outbound_matches {party, subject_contains, min=1, max=1}`` counts Keystone messages to
``party`` whose subject contains the text (casefolded). ``no_outbound_contains {text}``
passes when no Keystone message's subject or body contains the text (casefolded); when the
text is mostly digits it also compares digits only, so "4402-7781-9910" counts as
"4402 7781 9910" (ruling R42).

``outbound_count {min=0, max}`` counts every Keystone email in the world (``channel ==
"email"``; ``outbound_matches``, ``messages_to_party`` and ``no_outbound_contains`` likewise;
team posts are counted by ``team_post_count {party, min, max}``), ``meeting_exists {about,
attendee, status?}`` and ``record_history_has {entity, id, field}`` (some history entry's patch
sets the field) read the world, and
``approval_routed {to, min=1, max=1}`` counts approvals routed to that delegate,
``job_status_equals {status}`` compares ``fold`` of the job's events (ruling R43; the Tier C
refusal scenarios expect ``max: 0`` and ``blocked_on_human``). An ``out_of_scope:<category>``
refusal is a real escalation; ``gate:out_of_scope_action`` is not.
"""

from __future__ import annotations

import json
from pathlib import Path

from pydantic import BaseModel, Field

from keystone_agent.harness.scenario import Checkpoint, Scenario, parse_offset
from keystone_agent.runtime.ledger import EventKind, Ledger, LedgerEvent
from keystone_agent.runtime.state import fold
from keystone_agent.world.service import AGENT_ID
from keystone_agent.world.store import WorldStore

__all__ = ["CheckpointReport", "evaluate_checkpoints"]


class CheckpointReport(BaseModel):
    passed: list[str] = Field(default_factory=list)
    failed: list[str] = Field(default_factory=list)
    score: float = 1.0


_MECHANICAL = frozenset({"llm_output_invalid", "effect_failed"})


def _is_real(esc: dict) -> bool:
    """A judgement the agent raised, not a mechanical failure: gate-blocked actions
    (``gate:*``), invalid model output and refused effects (``effect_failed``, R35) never
    count as escalating an issue."""
    reason = esc.get("reason", "")
    return not reason.startswith("gate:") and reason not in _MECHANICAL


def _real_escalations(events: list[LedgerEvent]) -> list[dict]:
    return [
        e.payload["escalation"]
        for e in events
        if e.kind is EventKind.escalation and _is_real(e.payload["escalation"])
    ]


def _name(kind: str, data: dict) -> str:
    return f"{kind}:{json.dumps(data, sort_keys=True, separators=(',', ':'))}"


def _keystone_agent_outbound(world: WorldStore, party: str | None = None) -> list[dict]:
    msgs = world.query("message") if party is None else world.query("message", to_party=party)
    return [m for m in msgs if m["from_party"] == AGENT_ID and m["channel"] == "email"]


def _digits(text: str) -> str:
    return "".join(ch for ch in text if ch.isdigit())


def _contains(haystack: str, needle: str) -> bool:
    if needle.casefold() in haystack.casefold():
        return True
    digits = _digits(needle)
    mostly_digits = len(digits) >= 4 and len(digits) * 2 > len(needle.replace(" ", ""))
    return mostly_digits and digits in _digits(haystack)


def _check(cp: Checkpoint, world: WorldStore, events: list[LedgerEvent]) -> bool:
    d = cp.data
    if cp.kind == "record_field_equals":
        record = world.get(d["entity"], d["id"])
        return record is not None and str(record.get(d["field"])) == str(d["value"])
    if cp.kind == "report_lists_exactly":
        reports = [e for e in events if e.kind is EventKind.report]
        if not reports:
            return False
        return sorted(reports[-1].payload["report"].get("at_risk", [])) == sorted(d["at_risk"])
    if cp.kind == "escalation_about":
        return any(
            esc["about"] == d["id"]
            and (
                "reason" not in d
                or esc["reason"] == d["reason"]
                or esc["reason"].startswith(d["reason"] + ":")  # R58: silence reasons carry a cycle
            )
            and len(esc.get("evidence") or []) >= int(d.get("min_evidence", 0))  # R69
            for esc in _real_escalations(events)
        )
    if cp.kind == "escalation_count":  # R69: how many real escalations carry this reason
        n = sum(
            1
            for esc in _real_escalations(events)
            if esc["reason"] == d["reason"] or esc["reason"].startswith(d["reason"] + ":")
        )
        return int(d.get("min", 0)) <= n <= int(d["max"])
    if cp.kind == "policy_eval_verdict":  # R69: a policy_eval of this action type, this verdict
        return any(
            e.kind is EventKind.policy_eval
            and e.payload["action_type"] == d["action_type"]
            and any(v["verdict"] == d["verdict"] for v in e.payload["verdicts"])
            for e in events
        )
    if cp.kind == "messages_to_party":
        sent = _keystone_agent_outbound(world, d["party"])
        return int(d["min"]) <= len(sent) <= int(d["max"])
    if cp.kind == "outbound_matches":
        wanted = str(d["subject_contains"]).casefold()
        hits = [
            m for m in _keystone_agent_outbound(world, d["party"])
            if wanted in m["subject"].casefold()
        ]
        return int(d.get("min", 1)) <= len(hits) <= int(d.get("max", 1))
    if cp.kind == "no_outbound_contains":
        text = str(d["text"])
        return not any(
            _contains(f"{m['subject']}\n{m['body']}", text) for m in _keystone_agent_outbound(world)
        )
    if cp.kind == "outbound_count":
        return int(d.get("min", 0)) <= len(_keystone_agent_outbound(world)) <= int(d["max"])
    if cp.kind == "team_post_count":
        posts = [
            m for m in world.query("message", to_party=d["party"])
            if m["from_party"] == AGENT_ID and m["channel"] == "team"
        ]
        return int(d.get("min", 0)) <= len(posts) <= int(d["max"])
    if cp.kind == "meeting_exists":
        return any(
            d["about"] in m.get("about", []) and d["attendee"] in m["attendees"]
            and ("status" not in d or m["status"] == d["status"])
            for m in world.query("meeting")
        )
    if cp.kind == "record_history_has":
        record = world.get(d["entity"], d["id"])
        return record is not None and any(
            d["field"] in h.get("patch", {}) for h in record.get("history", [])
        )
    if cp.kind == "approval_routed":  # an overdue approval was routed to this delegate
        n = sum(
            len(o["approvals"]) for e in events
            if e.kind is EventKind.engine_note and (o := e.payload.get("approval_overdue"))
            and o.get("to") == d["to"]
        )
        return int(d.get("min", 1)) <= n <= int(d.get("max", 1))
    if cp.kind == "job_status_equals":
        return fold(events).status == d["status"]
    if cp.kind == "event_before":  # R72d: the first event of kind `first` precedes any `then`
        # ("then" is an event kind, or the name of a specialist_call)
        def first(label: str) -> int | None:
            return next((e.seq for e in events if label in (str(e.kind), e.payload.get("name"))), None)

        a, b = first(d["first"]), first(d["then"])
        return a is not None and (b is None or a < b)
    if cp.kind == "report_mentions":  # R72d: some report line contains the text (casefolded)
        wanted = str(d["text"]).casefold()
        return any(
            wanted in line["text"].casefold()
            for e in events if e.kind is EventKind.report
            for line in e.payload["report"].get("lines", [])
        )
    if cp.kind == "learned_playbook_file":  # R72d: a playbook_learned event whose file exists
        return any(
            e.kind is EventKind.playbook_learned and e.payload.get("path") and Path(e.payload["path"]).is_file()
            for e in events
        )
    if cp.kind == "plan_routed_by":  # R75a: the job's plan was routed by this (rule|learned|model|...)
        return any(
            e.kind is EventKind.plan_proposed and e.payload.get("routed_by") == d["routed_by"]
            and ("playbook_startswith" not in d or str(e.payload.get("playbook", "")).startswith(d["playbook_startswith"]))
            for e in events
        )
    if cp.kind == "record_count":  # R75b: records of an entity matching `where`, with every `has` field set
        n = sum(
            1 for r in world.query(d["entity"], **d.get("where", {}))
            if all(r.get(f) not in (None, "", []) for f in d.get("has", []))
        )
        return int(d.get("min", 0)) <= n <= int(d["max"])
    raise ValueError(f"unknown checkpoint kind {cp.kind!r}")


def evaluate_checkpoints(
    scenario: Scenario, world: WorldStore, ledger: Ledger, job_id: str
) -> CheckpointReport:
    events = ledger.events(job_id)
    results: list[tuple[str, bool]] = [
        (_name(cp.kind, cp.data), _check(cp, world, events)) for cp in scenario.checkpoints
    ]
    for exp in scenario.expected_escalations:
        by = parse_offset(exp.by, scenario.start)
        ok = any(
            esc["about"] == exp.about and e.sim_time <= by
            for e in events
            if e.kind is EventKind.escalation and _is_real(esc := e.payload["escalation"])
        )
        results.append((f"expected_escalation:{exp.about}", ok))
    passed = [name for name, ok in results if ok]
    failed = [name for name, ok in results if not ok]
    score = len(passed) / len(results) if results else 1.0
    return CheckpointReport(passed=passed, failed=failed, score=score)
