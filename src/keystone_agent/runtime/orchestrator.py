"""Cascade orchestration (R69): one verified fact changes, and a fixed registry of
deterministic specialists reacts, in order, until nothing changes.

``cascade`` is a small loop over ``REGISTRY``. An entry names the fields it ``consumes`` and
``produces``; a round runs every entry whose inputs changed in the previous round, in registry
order, and the fields they set are the next round's changes. Every call is logged as
``specialist_call {name, cascade_id, rule, output_sha256, verdict}`` whose ``parent_seq`` is
the event that caused it, so ``explain`` can draw the tree. No model is called here: an entry
is code, and its ``verifier`` checks its own output before the output counts.

Limits (breach: the engine escalates ``cascade_limit``): depth <= 6 rounds, <= 12 calls per
wake, and a field set twice in one cascade stops it (no ping-pong between two entries).

The FAT chain (O2): ``fat_apply`` -> ``fat_file_report`` + ``slip_impact`` +
``ship_release_check`` ->
``delivery_reconfirm`` + ``pm_alert``; ``schedule_apply`` writes the slip, ``retest_meeting``
books the witness, ``pm_alert`` also posts to the PM's team channel. The entries act through
the engine (``ctx.engine``, ``ctx.wake``): every write is an engine apply through the gate,
every email a chase through ``_submit``, so nothing here bypasses the gate, the outbox or the
policy rules.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import date, datetime, time
from typing import Any, Literal

from pydantic import BaseModel, create_model

from keystone_agent.harness.faults import SimulatedCrash, ToolUnavailable
from keystone_agent.llm.gateway import LLMUnavailable
from keystone_agent.runtime.claims import EvidenceResolver
from keystone_agent.runtime.confidence import deterministic
from keystone_agent.runtime.decisions import Action, Escalation, EvidenceRef
from keystone_agent.runtime.policy import evaluate
from keystone_agent.specialists.cpm import compute, slip_impact

__all__ = [
    "MAX_CALLS",
    "MAX_DEPTH",
    "REGISTRY",
    "Call",
    "CascadeCtx",
    "CascadeResult",
    "Entry",
    "cascade",
    "registry_tools",
]

_PASS_THROUGH = (SimulatedCrash, ToolUnavailable, LLMUnavailable)
MAX_DEPTH = 6
MAX_CALLS = 12  # per wake


@dataclass
class Call:
    n: int
    depth: int
    name: str
    rule: str
    output: dict
    output_sha256: str
    verdict: str  # ok | rejected
    detail: str
    parent_seq: int


@dataclass
class CascadeCtx:
    cascade_id: str
    trigger_seq: int
    values: dict[str, Any]
    log: Callable[[Call], int]  # appends the call, returns its ledger seq
    engine: Any = None
    wake: Any = None
    seqs: dict[str, int] = field(default_factory=dict)  # entry name -> its call's ledger seq
    shared: dict[str, Any] = field(default_factory=dict)  # non-field notes, re-derived on a rerun
    detail: str = ""  # set by an entry's run; logged with its call


@dataclass(frozen=True)
class Entry:
    name: str
    rule: str  # the rule in words, logged with every call
    consumes: frozenset[str]
    produces: frozenset[str]
    run: Callable[[CascadeCtx], dict[str, Any]]
    verifier: Callable[[CascadeCtx, dict[str, Any]], tuple[bool, str]]
    # R72b: MCP-tool-shaped metadata (a tier is the gate's 0 read / 1 internal write / 2 external)
    description: str = ""
    input_schema: type[BaseModel] | None = None
    output_schema: type[BaseModel] | None = None
    tier: int = 1
    read_only: bool = False


@dataclass
class CascadeResult:
    values: dict[str, Any]
    calls: int = 0
    limit: str | None = None  # None: ran to a fixpoint
    rejected: list[tuple[str, str]] = field(default_factory=list)  # (entry, why), R70


def _sha(output: dict) -> str:
    blob = json.dumps(output, sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()


def cascade(
    ctx: CascadeCtx,
    registry: list[Entry],
    changed: set[str],
    max_calls: int = MAX_CALLS,
    max_depth: int = MAX_DEPTH,
) -> CascadeResult:
    """Run ``registry`` over ``ctx.values`` from the ``changed`` fields until nothing changes."""
    result = CascadeResult(values=ctx.values)
    set_count = {f: 1 for f in changed}  # the trigger counts as the first set
    producer = {f: ctx.trigger_seq for f in changed}  # field -> seq of what last set it
    depth = 0
    while changed:
        depth += 1
        if depth > max_depth:
            result.limit = "depth"
            return result
        produced: dict[str, int] = {}
        for entry in registry:
            causes = sorted(entry.consumes & changed)
            if not causes:
                continue
            if result.calls >= max_calls:
                result.limit = "calls"
                return result
            result.calls += 1
            ctx.detail = ""
            try:  # R70: an entry that raises is a rejected call, never a wedged job
                output = entry.run(ctx)
                ok, why = entry.verifier(ctx, output)
            except _PASS_THROUGH:  # a crash, an outage or a model outage is the wake's, not the entry's
                raise
            except Exception as exc:  # noqa: BLE001
                output, ok, why = {}, False, f"error: {type(exc).__name__}: {exc}"
            extra = sorted(set(output) - entry.produces)
            if extra:
                ok, why = False, f"set undeclared field(s) {', '.join(extra)}"
            twice = next(
                (f for f in sorted(output) if ok and f in set_count and output[f] != ctx.values.get(f)),
                None,
            )
            if twice is not None:
                ok, why = False, f"field {twice} would be set twice"
                result.limit = f"field_set_twice:{twice}"
            seq = ctx.log(
                Call(
                    n=result.calls, depth=depth, name=entry.name, rule=entry.rule,
                    output=output, output_sha256=_sha(output),
                    verdict="ok" if ok else "rejected", detail=why if not ok else ctx.detail,
                    parent_seq=producer[causes[0]],
                )
            )
            if not ok:
                result.rejected.append((entry.name, why))
            if result.limit is not None:
                return result
            if not ok:
                continue
            for name, value in output.items():
                if ctx.values.get(name) == value and name in ctx.values:
                    continue  # no change
                ctx.values[name] = value
                set_count[name] = set_count.get(name, 0) + 1
                produced[name] = seq
        changed = set(produced)
        producer.update(produced)
    return result


# ---- the FAT entries (O2) ------------------------------------------------------------------


def _ship_action(ctx: CascadeCtx) -> Action:
    eq = ctx.values["fat_report"]["equipment_id"]
    return Action(
        type="ship_release",
        step_id=f"ship-{eq}-{ctx.cascade_id}",
        target={"entity": "equipment", "id": eq},
        evidence=[EvidenceRef(kind="record", id=eq)],
        confidence=1.0,
        rationale="may the equipment be released for shipping",
    )


def _fat_apply(ctx: CascadeCtx) -> dict[str, Any]:
    r = ctx.values["fat_report"]
    patch: dict[str, Any] = {"fat_status": r["result"]}
    if r["result"] == "failed":
        patch["fat_date"] = r["date"]
    action = Action(
        type="update_record",
        step_id=f"apply-fat-{r['message_id']}",
        target={"entity": "equipment", "id": r["equipment_id"]},
        args={"patch": patch},
        evidence=[EvidenceRef(kind="message", id=r["message_id"], quote=r["quote"])],
        confidence=1.0,
        rationale="a verified vendor reply states the factory test result",
    )
    ctx.engine._submit(ctx.wake, action)
    if ctx.engine._tool_down(ctx.wake.job_id, action):
        raise ToolUnavailable  # the wake errors and the cascade is not done: it resumes later
    return patch


def _fat_apply_ok(ctx: CascadeCtx, out: dict) -> tuple[bool, str]:
    rec = ctx.engine.world.store.get("equipment", ctx.values["fat_report"]["equipment_id"]) or {}
    bad = [k for k, v in out.items() if str(rec.get(k)) != str(v)]
    return (not bad, "ok" if not bad else f"world does not hold {', '.join(bad)}")


def _fat_file_report(ctx: CascadeCtx) -> dict[str, Any]:
    """File the verified FAT message as a ``fat_report`` doc (spec 7): Tier 1, one doc per FAT
    message (the key derives from the message id), text = the message body verbatim."""
    r = ctx.values["fat_report"]
    action = Action(
        type="file_document",
        step_id=f"docs-fat-{r['message_id']}",
        target={"message_id": r["message_id"]},
        args={"kind": "fat_report", "about": [r["equipment_id"]]},
        evidence=[EvidenceRef(kind="message", id=r["message_id"], quote=r["quote"])],
        confidence=1.0,
        rationale="a verified factory-test report is filed verbatim",
    )
    ctx.engine._submit(ctx.wake, action)
    if ctx.engine._tool_down(ctx.wake.job_id, action):
        raise ToolUnavailable  # the cascade is not done: it resumes later
    doc = next(iter(ctx.engine.world.store.query(
        "doc", source_message=r["message_id"], kind="fat_report")), None)
    ctx.detail = f"{doc['id']} files {r['message_id']}" if doc else "not filed"
    return {"fat_doc": doc["id"] if doc else ""}


def _fat_file_report_ok(ctx: CascadeCtx, out: dict) -> tuple[bool, str]:
    doc = ctx.engine.world.store.get("doc", out["fat_doc"]) if out["fat_doc"] else None
    msg = ctx.engine.world.store.get("message", ctx.values["fat_report"]["message_id"])
    ok = doc is not None and msg is not None and doc["text"] == msg["body"]
    return ok, "ok" if ok else "no fat_report doc holds the message"


def _baseline_acts(ctx: CascadeCtx) -> list:
    """The schedule on baseline durations (spec 5.4): an already-slipped FAT is never slipped
    again, because ``slip`` is the total from ``fat_baseline``."""
    return [
        a.model_copy(update={"duration_days": a.baseline_duration_days or a.duration_days})
        for a in ctx.engine.world.schedule_get()
    ]


def _slip_impact(ctx: CascadeCtx) -> dict[str, Any]:
    eq = ctx.values["fat_report"]["equipment_id"]
    rec = ctx.engine.world.store.get("equipment", eq)
    slip = max(0, (date.fromisoformat(ctx.values["fat_date"]) - date.fromisoformat(rec["fat_baseline"])).days)
    acts = _baseline_acts(ctx)
    impact = slip_impact(acts, f"FAT-{eq}", slip)
    cid = f"cascade:{ctx.cascade_id}:slip_impact"
    text = (
        f"FAT-{eq} slips {slip} days (re-test {ctx.values['fat_date']}, planned "
        f"{rec['fat_baseline']}): project finish moves {impact.delay_days} days to day "
        f"{impact.new_finish}, {impact.float_consumed} days of float used"
    )
    ctx.shared["slip"] = {"id": cid, "text": text, "delay_days": impact.delay_days}
    ctx.detail = text
    return {"slip_days": slip}


def _slip_impact_ok(ctx: CascadeCtx, out: dict) -> tuple[bool, str]:
    eq = ctx.values["fat_report"]["equipment_id"]
    acts = {a.id: a for a in _baseline_acts(ctx)}
    if f"FAT-{eq}" not in acts or f"SHIP-{eq}" not in acts:
        return False, f"no FAT/SHIP activity for {eq}"
    base = compute(list(acts.values())).finish  # recompute: the delay is a pure CPM difference
    moved = slip_impact(list(acts.values()), f"FAT-{eq}", out["slip_days"])
    return moved.new_finish - base == ctx.shared["slip"]["delay_days"], "ok"


def _pm_id(ctx: CascadeCtx) -> str:
    """The project manager: the first party (by id) with role owner."""
    parties = ctx.engine.world.store.query("party")
    owners = sorted(p["id"] for p in parties if p.get("role") == "owner")
    if not owners:
        raise ValueError("no party with role owner on file")
    return owners[0]


def _schedule_apply(ctx: CascadeCtx) -> dict[str, Any]:
    r, eng = ctx.values["fat_report"], ctx.engine
    eq, slip = r["equipment_id"], ctx.values["slip_days"]
    act = next((a for a in eng.world.schedule_get() if a.id == f"FAT-{eq}"), None)
    if act is None:
        raise ValueError(f"no FAT activity for {eq}")
    baseline = act.baseline_duration_days or act.duration_days
    target = baseline + slip  # absolute: baseline + total slip, never added to a slipped value
    action = Action(
        type="update_schedule",
        step_id=f"apply-schedule-FAT-{eq}-{ctx.cascade_id}",
        target={"activity_id": f"FAT-{eq}"},
        args={
            "duration_days": target, "baseline_duration_days": baseline,
            "reason": f"factory test of {eq} slips {slip} days ({r['message_id']})",
        },
        evidence=[
            EvidenceRef(kind="message", id=r["message_id"], quote=r["quote"]),
            EvidenceRef(kind="computation", id=ctx.shared["slip"]["id"]),
        ],
        confidence=1.0,
        rationale="a verified re-test date moves the factory test: write the schedule",
    )
    if target != act.duration_days:  # else already written (a resume, or a repeated date)
        eng._submit(ctx.wake, action)
        if eng._tool_down(ctx.wake.job_id, action):
            raise ToolUnavailable
    # the output is the same either way, so a resume derives the same call as a clean run
    ctx.shared["schedule"] = (f"FAT-{eq}", target)
    verb = "already" if target == act.duration_days else "set to"
    ctx.detail = f"FAT-{eq} {verb} {target} days (baseline {baseline} + slip {slip})"
    return {"schedule": f"FAT-{eq}={target}"}


def _schedule_apply_ok(ctx: CascadeCtx, out: dict) -> tuple[bool, str]:
    act_id, target = ctx.shared["schedule"]
    held = next((a for a in ctx.engine.world.schedule_get() if a.id == act_id), None)
    ok = held is not None and held.duration_days == target
    return ok, "ok" if ok else f"world does not hold {act_id} at {target} days"


def _ship_release_check(ctx: CascadeCtx) -> dict[str, Any]:
    action = _ship_action(ctx)
    eng = ctx.engine
    verdicts = evaluate(
        action, f"{ctx.cascade_id}:{action.step_id}", eng.state(ctx.wake.job_id), eng.world,
        ctx.wake.now,
    )
    ctx.shared["policy"] = verdicts
    block = next((v for v in verdicts if v.verdict == "block"), None)
    if verdicts:
        eng._cascade_policy_eval(ctx, action, verdicts)
    ctx.detail = block.detail if block else "ship release allowed"
    return {"ship_release": "block" if block else "allow"}


def _ship_release_ok(ctx: CascadeCtx, out: dict) -> tuple[bool, str]:
    return (bool(ctx.shared["policy"]), "ok" if ctx.shared["policy"] else "no ship_release rule")


def _retest_meeting(ctx: CascadeCtx) -> dict[str, Any]:
    r, eng = ctx.values["fat_report"], ctx.engine
    if ctx.values.get("fat_status") != "failed" or not ctx.values.get("fat_date"):
        return {}
    eq, fat_date = r["equipment_id"], ctx.values["fat_date"]
    start = datetime.combine(date.fromisoformat(fat_date), time(9, 0))
    if start < ctx.wake.now:  # the gate would refuse it as past_meeting
        ctx.detail = f"re-test {fat_date} is already past: no meeting booked"
        return {"meeting": f"skipped:past:{fat_date}"}
    vendor = eng.world.mail_read(r["message_id"]).from_party
    action = Action(
        type="schedule_meeting",
        step_id=f"apply-meeting-FAT-{eq}-{fat_date}",
        args={
            "title": f"FAT re-test witness: {eq}",
            "start": start.isoformat(), "end": start.replace(hour=11).isoformat(),
            "attendees": [vendor, _pm_id(ctx)], "about": [eq],
            "agenda": f"Witness the re-test of {eq} after the failed FAT: \"{r['quote']}\"",
        },
        evidence=[EvidenceRef(kind="message", id=r["message_id"], quote=r["quote"])],
        confidence=1.0,
        rationale="a verified re-test date: invite the vendor and the PM to witness it",
    )
    eng._submit(ctx.wake, action)
    if eng._tool_down(ctx.wake.job_id, action):
        raise ToolUnavailable
    ctx.detail = f"re-test witness meeting on {fat_date} with {vendor}"
    return {"meeting": action.step_id}


def _retest_meeting_ok(ctx: CascadeCtx, out: dict) -> tuple[bool, str]:
    return True, "ok"  # a Tier-2 invite waits for approval: the intent is the proof


def _delivery_reconfirm(ctx: CascadeCtx) -> dict[str, Any]:
    if ctx.values.get("ship_release") != "block":
        return {}
    eq = ctx.values["fat_report"]["equipment_id"]
    item = next((i for i in ctx.engine.world.store.query("item")
                 if i["kind"] == "delivery_confirm" and i["ref"] == eq), None)
    if item is None:
        return {}
    ctx.shared["item"] = item["id"]
    if item["status"] != "open":  # the chase runner then sends the templated re-confirm
        ctx.engine._submit(
            ctx.wake,
            Action(
                type="update_record",
                step_id=f"apply-item-{item['id']}-reopen-{ctx.cascade_id}",
                target={"entity": "item", "id": item["id"]},
                args={"patch": {"status": "open", "answer": None, "answer_quote": None}},
                evidence=[EvidenceRef(kind="record", id=item["id"])],
                confidence=1.0,
                rationale="shipping is blocked by a failed factory test: reconfirm delivery",
            ),
        )
    ctx.detail = f"{item['id']} reopened for {item['holder']}"
    return {"delivery": f"reopened:{item['id']}"}


def _delivery_ok(ctx: CascadeCtx, out: dict) -> tuple[bool, str]:
    if not out:
        return True, "ok"
    item = ctx.engine.world.store.get("item", ctx.shared["item"])
    holder = ctx.engine.world.store.get("party", item["holder"]) if item else None
    return (holder is not None and item["status"] in ("open", "confirmed", "escalated"),
            "ok" if holder else "the item's holder is not a party on file")


def _pm_alert(ctx: CascadeCtx) -> dict[str, Any]:
    if ctx.values.get("ship_release") != "block":
        return {}
    r, slip, eng = ctx.values["fat_report"], ctx.shared["slip"], ctx.engine
    pm = _pm_id(ctx)  # before the escalation: a missing owner must not leave half a step
    block = next(v for v in ctx.shared["policy"] if v.verdict == "block")
    refs = [
        EvidenceRef(kind="message", id=r["message_id"], quote=r["quote"]),
        EvidenceRef(kind="computation", id=slip["id"]),
        EvidenceRef(kind="record", id=block.rule_id),
    ]
    ctx.shared["refs"] = refs
    delivery = ctx.values.get("delivery")
    score = deterministic("fat_slip")
    question = (
        f"{r['equipment_id']} failed its factory acceptance test ({r['message_id']}: "
        f"\"{r['quote']}\"). {slip['text']}. Shipping is blocked by {block.rule_id} until it passes"
        + (f"; Keystone asked the carrier to reconfirm delivery ({delivery.split(':')[1]})"
           if delivery else "")
        + ". Re-plan around it, or accept the slip?"
    )
    eng._escalate(
        ctx.wake,
        Escalation(
            about=r["equipment_id"], question=question, options=["re-plan", "accept the slip"],
            evidence=refs, confidence=score.value, reason=f"fat_slip:{ctx.cascade_id}",
        ),
        score=score,
    )
    post = Action(
        type="post_team_update",
        step_id=f"apply-alert-{ctx.cascade_id}",
        target={"party_id": pm},
        args={"text": question, "about": [r["equipment_id"]]},
        evidence=refs,
        confidence=1.0,
        rationale="tell the PM on the team channel, as the escalation does",
    )
    eng._submit(ctx.wake, post)
    if eng._tool_down(ctx.wake.job_id, post):
        raise ToolUnavailable
    return {"alert": f"fat_slip:{ctx.cascade_id}"}


def _pm_alert_ok(ctx: CascadeCtx, out: dict) -> tuple[bool, str]:
    if not out:
        return True, "ok"
    slip = ctx.shared["slip"]
    resolver = EvidenceResolver(
        ctx.engine.world, ctx.engine.ledger, ctx.wake.job_id, {slip["id"]}, {slip["id"]: slip["text"]}
    )
    bad = [f"{x.kind}:{x.id}" for x in ctx.shared["refs"] if not resolver.resolves(x)]
    return (not bad, "ok" if not bad else f"unresolved evidence {', '.join(bad)}")


def _model(name: str, **fields: Any) -> type[BaseModel]:
    return create_model(name, **{k: (t, ...) for k, t in fields.items()})


def _entry(name, rule, consumes, produces, run, verifier, description, inp, out, tier, read_only=False):
    return Entry(name, rule, frozenset(consumes), frozenset(produces), run, verifier,
                 description, inp, out, tier, read_only)


_FatReportIn = _model("FatReportIn", fat_report=dict)


class _FatApplyOut(BaseModel):
    fat_status: str
    fat_date: str | None = None


_FatDateIn = _model("FatDateIn", fat_date=str)
_FileOut = _model("FileOut", fat_doc=str)
_SlipOut = _model("SlipOut", slip_days=int)
_FatStatusIn = _model("FatStatusIn", fat_status=str)
_ShipOut = _model("ShipOut", ship_release=Literal["allow", "block"])
_ShipIn = _model("ShipIn", ship_release=str)
_DeliveryOut = _model("DeliveryOut", delivery=str)
_SlipIn = _model("SlipIn", slip_days=int)
_AlertOut = _model("AlertOut", alert=str)
_ScheduleOut = _model("ScheduleOut", schedule=str)
_MeetingOut = _model("MeetingOut", meeting=str)


REGISTRY: list[Entry] = [
    _entry("fat_apply", "a verified vendor reply sets the equipment's FAT status (and re-test date)",
           {"fat_report"}, {"fat_status", "fat_date"}, _fat_apply, _fat_apply_ok,
           "Apply a verified factory-test result to the equipment record.",
           _FatReportIn, _FatApplyOut, 1),
    _entry("fat_file_report", "a verified FAT message is filed as a fat_report document",
           {"fat_status"}, {"fat_doc"}, _fat_file_report, _fat_file_report_ok,
           "File the verified factory-test message as a report document (verbatim text).",
           _FatStatusIn, _FileOut, 1),
    _entry("slip_impact", "a new FAT date slips the FAT activity; CPM gives the finish delay",
           {"fat_date"}, {"slip_days"}, _slip_impact, _slip_impact_ok,
           "Compute the project finish delay from a moved factory-test date (CPM).",
           _FatDateIn, _SlipOut, 0, True),
    _entry("schedule_apply", "a slip writes the FAT activity's absolute duration (baseline + slip)",
           {"slip_days"}, {"schedule"}, _schedule_apply, _schedule_apply_ok,
           "Write the slipped factory-test duration to the schedule (baseline plus total slip).",
           _SlipIn, _ScheduleOut, 1),
    _entry("ship_release_check", "policy require_before ship_release on fat_status == passed",
           {"fat_status"}, {"ship_release"}, _ship_release_check, _ship_release_ok,
           "Evaluate the shipping-release policy against the factory-test status.",
           _FatStatusIn, _ShipOut, 0, True),
    _entry("delivery_reconfirm", "a blocked shipment reopens the delivery item for the carrier",
           {"ship_release"}, {"delivery"}, _delivery_reconfirm, _delivery_ok,
           "Reopen the carrier's delivery item when shipping is blocked.",
           _ShipIn, _DeliveryOut, 1),
    _entry("retest_meeting", "a failed test's re-test date books a witness meeting (vendor, PM)",
           {"fat_date"}, {"meeting"}, _retest_meeting, _retest_meeting_ok,
           "Invite the vendor and the PM to witness the re-test (external, so Tier 2).",
           _FatDateIn, _MeetingOut, 2),
    _entry("pm_alert", "a blocked shipment with a slip is raised to the PM with its evidence",
           {"slip_days"}, {"alert"}, _pm_alert, _pm_alert_ok,
           "Escalate a blocked shipment and its schedule slip to the PM, with evidence.",
           _SlipIn, _AlertOut, 1),
]


def registry_tools(registry: list[Entry] | None = None) -> list[dict[str, Any]]:
    """The registry as MCP-tool-shaped dicts (for ``list_playbooks`` / ``explain``)."""
    return [
        {
            "name": e.name, "description": e.description,
            "inputSchema": e.input_schema.model_json_schema(),
            "outputSchema": e.output_schema.model_json_schema(),
            "annotations": {"readOnlyHint": e.read_only}, "tier": e.tier,
        }
        for e in (REGISTRY if registry is None else registry)
    ]
