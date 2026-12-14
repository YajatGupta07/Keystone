"""Critical path method over finish-to-start activities, plus submittal schedule risk.

Times are integer calendar-day offsets from day 0. Links carry no lags.
Everything here is deterministic: the same inputs always give the same outputs.
"""

from __future__ import annotations

import heapq
from collections import defaultdict
from datetime import date, timedelta
from typing import Literal

from pydantic import BaseModel, Field

from keystone_agent.runtime.decisions import EvidenceRef
from keystone_agent.world.models import Activity, Submittal


class CpmResult(BaseModel):
    es: dict[str, int]
    ef: dict[str, int]
    ls: dict[str, int]
    lf: dict[str, int]
    total_float: dict[str, int]
    critical: set[str]
    finish: int


class SlipImpact(BaseModel):
    new_finish: int
    delay_days: int
    float_consumed: int


class RiskItem(BaseModel):
    submittal_id: str
    at_risk: bool | None
    basis: Literal["vendor_date", "hedged_vendor_date", "no_vendor_date", "no_schedule"]
    arrival_day: int | None
    late_start_day: int | None  # None: the submittal is not linked to a schedule
    margin_days: int | None
    evidence: list[EvidenceRef] = Field(default_factory=list)


def _topological_order(activities: list[Activity]) -> list[str]:
    """Kahn's algorithm. Ties are broken by activity id so the order is deterministic."""
    by_id: dict[str, Activity] = {}
    for activity in activities:
        if activity.id in by_id:
            raise ValueError(f"duplicate activity id: {activity.id}")
        by_id[activity.id] = activity

    successors: dict[str, list[str]] = defaultdict(list)
    indegree = {aid: 0 for aid in by_id}
    for activity in by_id.values():
        for pred in activity.predecessors:
            if pred not in by_id:
                raise ValueError(f"{activity.id} has unknown predecessor {pred}")
            successors[pred].append(activity.id)
            indegree[activity.id] += 1

    ready = [aid for aid, deg in indegree.items() if deg == 0]
    heapq.heapify(ready)
    order: list[str] = []
    while ready:
        current = heapq.heappop(ready)
        order.append(current)
        for nxt in successors[current]:
            indegree[nxt] -= 1
            if indegree[nxt] == 0:
                heapq.heappush(ready, nxt)

    if len(order) != len(by_id):
        stuck = sorted(aid for aid in by_id if aid not in order)
        raise ValueError(f"cycle detected among activities: {', '.join(stuck)}")
    return order


def compute(activities: list[Activity]) -> CpmResult:
    """Forward and backward pass. Raises ValueError on cycles or unknown predecessors."""
    order = _topological_order(activities)
    by_id = {a.id: a for a in activities}
    successors: dict[str, list[str]] = defaultdict(list)
    for activity in activities:
        for pred in activity.predecessors:
            successors[pred].append(activity.id)

    es: dict[str, int] = {}
    ef: dict[str, int] = {}
    for aid in order:
        activity = by_id[aid]
        es[aid] = max((ef[p] for p in activity.predecessors), default=0)
        ef[aid] = es[aid] + activity.duration_days

    finish = max(ef.values(), default=0)

    lf: dict[str, int] = {}
    ls: dict[str, int] = {}
    for aid in reversed(order):
        succ = successors[aid]
        lf[aid] = min((ls[s] for s in succ), default=finish)
        ls[aid] = lf[aid] - by_id[aid].duration_days

    total_float = {aid: ls[aid] - es[aid] for aid in order}
    critical = {aid for aid, slack in total_float.items() if slack == 0}
    return CpmResult(
        es=es,
        ef=ef,
        ls=ls,
        lf=lf,
        total_float=total_float,
        critical=critical,
        finish=finish,
    )


def slip_impact(activities: list[Activity], activity_id: str, slip_days: int) -> SlipImpact:
    """Recompute with one activity's duration increased by slip_days."""
    if slip_days < 0:
        raise ValueError("slip_days must be non-negative")
    original = compute(activities)
    if activity_id not in original.total_float:
        raise ValueError(f"unknown activity: {activity_id}")

    slipped = [
        a.model_copy(update={"duration_days": a.duration_days + slip_days})
        if a.id == activity_id
        else a
        for a in activities
    ]
    new = compute(slipped)
    return SlipImpact(
        new_finish=new.finish,
        delay_days=new.finish - original.finish,
        float_consumed=min(slip_days, original.total_float[activity_id]),
    )


RECONFIRM_BUSINESS_DAYS = 2  # a non-firm promise is re-confirmed this long before it (R48)


def reconfirm_date(promised: date, n: int = RECONFIRM_BUSINESS_DAYS) -> date:
    """The business day ``n`` business days before ``promised`` (weekends skipped)."""
    current, counted = promised, 0
    while counted < n:
        current -= timedelta(days=1)
        if current.weekday() < 5:
            counted += 1
    return current


def submittal_schedule_risk(
    submittals: list[Submittal],
    cpm: CpmResult,
    day0: date,
    promised: dict[str, date],
) -> list[RiskItem]:
    """Decide which submittals threaten their needed-for activity's late start.

    arrival_day = (vendor date - day0) + review_days + fab_lead_days
    at risk     = arrival_day > late start day of the needed-for activity

    A tentative or conditional date (``promised_firm is False``, ruling R48) never clears the
    risk: its basis is ``hedged_vendor_date`` (``no_vendor_date`` keeps meaning "no date at
    all"), and it is at risk if even that date is late, else unknown (None), never "ok".
    An empty ``needed_for`` (an imported log with no schedule) is ``no_schedule``: unknown too.
    """
    items: list[RiskItem] = []
    for submittal in submittals:
        if not submittal.needed_for:
            quote = f"{submittal.id} is not linked to a schedule activity, so its risk is unknown"
            items.append(RiskItem(
                submittal_id=submittal.id, at_risk=None, basis="no_schedule", arrival_day=None,
                late_start_day=None, margin_days=None,
                evidence=[EvidenceRef(kind="computation", id=f"cpm-risk:{submittal.id}", quote=quote)]))
            continue
        if submittal.needed_for not in cpm.ls:
            raise ValueError(
                f"{submittal.id} needed_for unknown activity {submittal.needed_for}"
            )
        late_start = cpm.ls[submittal.needed_for]
        vendor_date = promised.get(submittal.id, submittal.promised_date)
        activity_ref = EvidenceRef(kind="activity", id=submittal.needed_for)
        computation_id = f"cpm-risk:{submittal.id}"

        if vendor_date is None:
            items.append(
                RiskItem(
                    submittal_id=submittal.id,
                    at_risk=None,
                    basis="no_vendor_date",
                    arrival_day=None,
                    late_start_day=late_start,
                    margin_days=None,
                    evidence=[
                        EvidenceRef(
                            kind="computation",
                            id=computation_id,
                            quote=(
                                f"no vendor date for {submittal.id}; "
                                f"late start day {late_start} of {submittal.needed_for}"
                            ),
                        ),
                        activity_ref,
                    ],
                )
            )
            continue

        promised_day = (vendor_date - day0).days
        arrival = promised_day + submittal.review_days + submittal.fab_lead_days
        margin = late_start - arrival
        if submittal.promised_firm is False:
            late = arrival > late_start
            items.append(
                RiskItem(
                    submittal_id=submittal.id,
                    at_risk=True if late else None,
                    basis="hedged_vendor_date",
                    arrival_day=arrival,
                    late_start_day=late_start,
                    margin_days=margin,
                    evidence=[
                        EvidenceRef(
                            kind="computation",
                            id=computation_id,
                            quote=(
                                f"not firm: vendor date {vendor_date.isoformat()} is tentative "
                                f"(day {promised_day}) + review {submittal.review_days} + fab "
                                f"{submittal.fab_lead_days} = day {arrival} "
                                f"{'>' if late else '<='} late start day {late_start} of "
                                f"{submittal.needed_for}"
                            ),
                        ),
                        activity_ref,
                    ],
                )
            )
            continue
        items.append(
            RiskItem(
                submittal_id=submittal.id,
                at_risk=arrival > late_start,
                basis="vendor_date",
                arrival_day=arrival,
                late_start_day=late_start,
                margin_days=margin,
                evidence=[
                    EvidenceRef(
                        kind="computation",
                        id=computation_id,
                        quote=(
                            f"promised {vendor_date.isoformat()} (day {promised_day}) "
                            f"+ review {submittal.review_days} + fab {submittal.fab_lead_days} "
                            f"= day {arrival} {'>' if arrival > late_start else '<='} "
                            f"late start day {late_start} of {submittal.needed_for}"
                        ),
                    ),
                    activity_ref,
                ],
            )
        )
    return items
