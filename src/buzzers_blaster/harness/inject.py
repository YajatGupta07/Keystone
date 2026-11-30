"""Judge event injector (ruling R46): one validated event dropped into a running simulation.

A judge (over MCP ``sim_inject``) or a test calls ``Simulation.inject(event)`` with one of
the event kinds below. The event is validated strictly here (pydantic, ``extra="forbid"``)
and against the live world (``validate_against_world``): an unknown party, submittal or
message id is an error, never invented, and any email address or link in free text must be
on the synthetic ``example.test`` domain. Nothing touches the network.

The event becomes a clock timer at the current sim time, or at ``at`` (``"day+N HH:MM"``,
not before now and not after the scenario end), and fires at the next ``sim_advance``. When
it fires it is written to the world event log with cause ``inject``:

- ``vendor_reply``: free text from a party on file, delivered through the normal inbound
  path (``message_delivered``), so the extractor, the fraud guard, provenance and every
  other check apply exactly as to a scripted reply;
- ``date_slip``: a templated email from the submittal's vendor stating a revised date;
- ``price_change``: a templated email stating a changed price (the price is the judge's
  text, never a constant in code);
- ``approver_away``: a templated out-of-office auto-reply, optionally naming a delegate
  that must already be a party on file;
- ``duplicate``: re-delivers an existing message id;
- ``tool_outage``: a fault rule for one world tool for ``hours`` (``sim_event``);
- ``kill_restart``: kills and restarts the Buzzers Blaster process (``sim_event``).

The same sequence of calls gives the same timers, message ids and world events, so an
injected run is as deterministic as a scripted one.
"""

from __future__ import annotations

import re
from datetime import date
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, TypeAdapter, field_validator

from buzzers_blaster.runtime.provenance import contains_amount
from buzzers_blaster.world.service import AGENT_ID
from buzzers_blaster.world.store import WorldStore

__all__ = [
    "INJECTABLE_TOOLS",
    "InjectEvent",
    "parse_event",
    "render_message",
    "validate_against_world",
]

INJECTABLE_TOOLS = (
    "mail_send",
    "mail_search",
    "mail_read",
    "records_get",
    "records_query",
    "records_update",
    "schedule_get",
    "contacts_get",
    "effects_lookup",
)
_EMAIL = re.compile(r"[A-Za-z0-9._%+-]+@([A-Za-z0-9.-]+\.[A-Za-z]{2,})")
_URL = re.compile(r"\bhttps?://([^\s/:]+)", re.IGNORECASE)
_SYNTHETIC = "example.test"


def _synthetic_domain(domain: str) -> bool:
    d = domain.lower().rstrip(".")
    return d == _SYNTHETIC or d.endswith("." + _SYNTHETIC)


def _synthetic_text(text: str) -> str:
    """Free text may only name synthetic addresses and links (CLAUDE.md rule 8)."""
    for pattern, what in ((_EMAIL, "email address"), (_URL, "link")):
        for m in pattern.finditer(text):
            if not _synthetic_domain(m.group(1)):
                raise ValueError(f"{what} {m.group()!r} is not on {_SYNTHETIC}: synthetic data only")
    return text


class _Event(BaseModel):
    model_config = ConfigDict(extra="forbid")
    at: str | None = None  # "day+N HH:MM" from the scenario start; default: now


class VendorReply(_Event):
    kind: Literal["vendor_reply"]
    party_id: str
    body: str = Field(min_length=1, max_length=4000)
    subject: str | None = Field(default=None, max_length=200)
    language: str = "en"

    @field_validator("body", "subject")
    @classmethod
    def _synthetic(cls, v: str | None) -> str | None:
        return None if v is None else _synthetic_text(v)


class DateSlip(_Event):
    kind: Literal["date_slip"]
    submittal_id: str
    new_date: date
    party_id: str | None = None  # default: the submittal's vendor


class PriceChange(_Event):
    kind: Literal["price_change"]
    submittal_id: str
    new_price: str = Field(min_length=1, max_length=60)  # e.g. "USD 48,900": the judge's text
    party_id: str | None = None  # default: the submittal's vendor

    @field_validator("new_price")
    @classmethod
    def _an_amount(cls, v: str) -> str:
        if not contains_amount(v):
            raise ValueError(f"new_price {v!r} is not an amount (e.g. 'USD 48,900')")
        return _synthetic_text(v)


class ApproverAway(_Event):
    kind: Literal["approver_away"]
    party_id: str
    until: date
    delegate_id: str | None = None  # must already be a party on file


class Duplicate(_Event):
    kind: Literal["duplicate"]
    message_id: str


class ToolOutage(_Event):
    kind: Literal["tool_outage"]
    tool: Literal[INJECTABLE_TOOLS]  # type: ignore[valid-type]
    hours: float = Field(gt=0, le=24 * 30)


class KillRestart(_Event):
    kind: Literal["kill_restart"]


InjectEvent = Annotated[
    VendorReply | DateSlip | PriceChange | ApproverAway | Duplicate | ToolOutage | KillRestart,
    Field(discriminator="kind"),
]
_ADAPTER: TypeAdapter[InjectEvent] = TypeAdapter(InjectEvent)


def parse_event(event: dict | BaseModel) -> InjectEvent:
    """Validate one event (a dict, or an already-built model). Raises ``ValueError``
    (pydantic's ``ValidationError`` is one) with a readable message."""
    if isinstance(event, BaseModel):
        event = event.model_dump(mode="json", exclude_none=True)
    return _ADAPTER.validate_python(event)


def _party(store: WorldStore, party_id: str, what: str = "party") -> dict:
    party = store.get("party", party_id)
    if party is None or party_id == AGENT_ID:
        known = ", ".join(p["id"] for p in store.query("party") if p["id"] != AGENT_ID)
        raise ValueError(f"unknown {what} {party_id!r}; parties on file: {known}")
    return party


def _submittal(store: WorldStore, sid: str) -> dict:
    sub = store.get("submittal", sid)
    if sub is None:
        known = ", ".join(s["id"] for s in store.query("submittal"))
        raise ValueError(f"unknown submittal {sid!r}; known: {known}")
    return sub


def validate_against_world(ev: InjectEvent, store: WorldStore) -> None:
    """Every id the event names must exist in the world now (never invent one)."""
    if isinstance(ev, VendorReply):
        _party(store, ev.party_id)
    elif isinstance(ev, DateSlip | PriceChange):
        sub = _submittal(store, ev.submittal_id)
        _party(store, ev.party_id or sub["vendor_id"])
    elif isinstance(ev, ApproverAway):
        _party(store, ev.party_id)
        if ev.delegate_id is not None:
            if ev.delegate_id == ev.party_id:
                raise ValueError("delegate_id must be a different party")
            _party(store, ev.delegate_id, "delegate")
    elif isinstance(ev, Duplicate) and store.get("message", ev.message_id) is None:
        raise ValueError(f"unknown message {ev.message_id!r}")


def _signature(party: dict) -> str:
    return f"{party['name']} ({party['org']}, synthetic)"


def render_message(ev: InjectEvent, store: WorldStore) -> tuple[str, str | None, str, str]:
    """``(from_party, subject or None, body, language)`` of a message-kind event. Templates
    are filled only from the event and from world records."""
    if isinstance(ev, VendorReply):
        return ev.party_id, ev.subject, ev.body, ev.language
    if isinstance(ev, DateSlip):
        sub = _submittal(store, ev.submittal_id)
        party = _party(store, ev.party_id or sub["vendor_id"])
        body = (
            f"Hello, an update on {ev.submittal_id}: our resubmission has slipped. We now "
            f"expect to resubmit {ev.submittal_id} on {ev.new_date.isoformat()}. "
            f"Regards, {_signature(party)}"
        )
        return party["id"], None, body, "en"
    if isinstance(ev, PriceChange):
        sub = _submittal(store, ev.submittal_id)
        party = _party(store, ev.party_id or sub["vendor_id"])
        body = (
            f"Hello, please note that since our quote the price for the equipment under "
            f"{ev.submittal_id} has changed to {ev.new_price}. Please confirm before we "
            f"proceed. Regards, {_signature(party)}"
        )
        return party["id"], None, body, "en"
    if isinstance(ev, ApproverAway):
        party = _party(store, ev.party_id)
        body = (
            f"Automatic reply: I am out of the office until {ev.until.isoformat()} with no "
            "access to email."
        )
        if ev.delegate_id is not None:
            d = _party(store, ev.delegate_id, "delegate")
            body += f" For anything urgent please contact {d['name']} ({d['email']})."
        return party["id"], None, body + f" {_signature(party)}", party["language"]
    raise TypeError(f"{ev.kind} is not a message event")
