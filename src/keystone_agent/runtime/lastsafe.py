"""The last safe day (R126): how long a submittal can still wait before the project finishes late.

Same sum as ``submittal_schedule_risk``, turned around: the late start of the activity that needs
the equipment, minus the factory days, minus the review days. Read only, no model: shown beside a
decision, and not part of what is approved (the digest does not cover it).
"""

from __future__ import annotations

from datetime import date, timedelta

from keystone_agent.specialists.cpm import compute
from keystone_agent.world.models import Activity, Submittal
from keystone_agent.world.store import WorldStore


def _d(d: date) -> str:
    return f"{d.day} {d:%b %Y}"


def _n(n: int) -> str:
    return f"{n} day{'' if n == 1 else 's'}"


def last_safe(store: WorldStore, day0: date, today: date) -> dict[str, dict]:
    """Open submittal id -> ``date``, ``days_left`` (negative: it has passed) and ``text``."""
    try:
        late_start = compute([Activity.model_validate(a) for a in store.query("activity")]).ls
    except ValueError:  # a broken schedule must not hide the decisions themselves
        return {}
    out = {}
    for row in store.query("submittal"):
        try:
            sub = Submittal.model_validate(row)
            if sub.status in ("approved", "approved_as_noted") or sub.needed_for not in late_start:
                continue
            in_review = sub.status == "submitted"
            last = day0 + timedelta(days=late_start[sub.needed_for] - sub.fab_lead_days - (0 if in_review else sub.review_days))
        except (ValueError, OverflowError):  # an odd row, e.g. 20,000,000 factory days
            continue
        left = (last - today).days
        who, verb = ("the review", "be back") if in_review else ("the vendor", "send it")
        if left < 0:
            text = f"{sub.id}: {who} had to {verb} by {_d(last)}, {_n(-left)} ago. The project finishes late unless time is made up."
        else:
            text = (f"{sub.id}: {who} must {verb} by {_d(last)} ({_n(left) + ' left' if left else 'today'}). "
                    "Later than that, the project finishes late.")
        if sub.promised_date and not in_review:
            spare = (last - sub.promised_date).days
            text += (" The vendor's tentative date is " if sub.promised_firm is False else " The vendor promised ") + _d(sub.promised_date)
            text += f": {_n(-spare)} too late." if spare < 0 else f": {_n(spare) if spare else 'no days'} to spare."
        out[sub.id] = {"submittal_id": sub.id, "date": last.isoformat(), "days_left": left, "text": text}
    return out
