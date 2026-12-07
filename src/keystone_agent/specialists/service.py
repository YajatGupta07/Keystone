"""The deterministic specialists as JSON tools (R77a).

Each function takes plain JSON (records passed in, never a db handle) and returns a pydantic
model, so the same function backs both the in-process specialists and the ``specialists`` MCP
server (``mcp/specialists_server.py``). They are read-only: they advise, the engine acts.
This module deliberately has no ``from __future__ import annotations``: the MCP server reads
the real annotations to build each tool's input and output schema.
"""

from datetime import date, datetime, timedelta

from pydantic import BaseModel

from keystone_agent.harness.clock import add_business_days
from keystone_agent.runtime.procure import Reconciled, checked_bids
from keystone_agent.runtime.procure import reconcile as _reconcile
from keystone_agent.specialists import procure as _p
from keystone_agent.specialists.cpm import RiskItem, compute, submittal_schedule_risk
from keystone_agent.world.models import Activity, Submittal

MAX_GAP_BUSINESS_DAYS = 2  # a carrier may pick up at most this long after the vendor ships (R77b)


class _Records:
    """A read-only stand-in for the world store over records passed in as JSON."""

    def __init__(self, **by_entity: list[dict]) -> None:
        self._rows = by_entity

    def query(self, entity: str, **filters) -> list[dict]:
        return [r for r in self._rows.get(entity, []) if all(r.get(k) == v for k, v in filters.items())]

    def get(self, entity: str, id: str) -> dict | None:
        return next((r for r in self._rows.get(entity, []) if r["id"] == id), None)


class VendorsOut(BaseModel):
    vendors: list[str]


class BidsOut(BaseModel):
    bids: list[_p.BidRow]


class ChecksOut(BaseModel):
    doc_id: str
    checks: list[_p.Check]


class RiskOut(BaseModel):
    risks: list[RiskItem]


class DateCheck(BaseModel):
    ok: bool
    vendor_ship: str
    carrier_pickup: str
    gap_business_days: int | None  # None when the pickup is before the ship date
    reasons: list[str]  # pickup_before_ship | gap_over_2_business_days | misses_on_site_date


def find_vendors(parties: list[dict], equipment_class: str) -> VendorsOut:
    """Vendors (party records) whose capabilities list the equipment class, sorted by id."""
    hits = _p.find_vendors(_Records(party=parties), equipment_class)
    return VendorsOut(vendors=[h.vendor_id for h in hits])


def compare_bids(package: str, docs: list[dict], currency: str = "USD") -> BidsOut:
    """Rank a package's quote documents by computed total (parsed and verified, never trusted).
    Only quotes in ``currency`` are ranked; another currency is flagged, never converted."""
    return BidsOut(bids=_p.compare_bids(_Records(doc=docs), package, currency))


def spec_check(doc: dict, spec: dict) -> ChecksOut:
    """Pass/fail/unknown per spec requirement for one quote document."""
    return ChecksOut(doc_id=doc["id"], checks=_p.spec_check(_p.parse_quote(doc), spec))


def reconcile(package: str, docs: list[dict], spec: dict, today: str) -> Reconciled:
    """Pick the bid to order and list the disagreements (both sides cited)."""
    store = _Records(doc=docs)
    rows = _p.compare_bids(store, package, _p.spec_currency(spec))
    parses, checks = checked_bids(store, rows, spec)
    return _reconcile(rows, parses, checks, spec, date.fromisoformat(today))


def cpm_risk(activities: list[dict], submittals: list[dict], day0: str, promised: dict[str, str]) -> RiskOut:
    """Which submittals threaten the late start of the activity that needs them (CPM)."""
    cpm = compute([Activity.model_validate(a) for a in activities])
    return RiskOut(risks=submittal_schedule_risk(
        [Submittal.model_validate(s) for s in submittals], cpm, date.fromisoformat(day0),
        {k: date.fromisoformat(v) for k, v in promised.items()},
    ))


def cross_check_dates(vendor_ship: str, carrier_pickup: str, on_site: str | None = None) -> DateCheck:
    """Does the carrier's pickup date fit the vendor's ship date (R77b)? It must not be before
    it, nor more than 2 business days after it, and must not miss the on-site date if given."""
    ship, pick = date.fromisoformat(vendor_ship), date.fromisoformat(carrier_pickup)
    reasons, gap = [], None
    if pick < ship:
        reasons.append("pickup_before_ship")
    else:
        d, gap = ship, 0
        while d < pick:
            d += timedelta(days=1)
            gap += d.weekday() < 5
        if pick > add_business_days(datetime.combine(ship, datetime.min.time()), MAX_GAP_BUSINESS_DAYS).date():
            reasons.append("gap_over_2_business_days")
    if on_site and pick > date.fromisoformat(on_site):
        reasons.append("misses_on_site_date")
    return DateCheck(ok=not reasons, vendor_ship=vendor_ship, carrier_pickup=carrier_pickup,
                     gap_business_days=gap, reasons=reasons)


TOOLS = {f.__name__: f for f in (find_vendors, compare_bids, spec_check, reconcile, cpm_risk, cross_check_dates)}
