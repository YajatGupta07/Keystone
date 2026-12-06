"""Pydantic models for entities held in the world store.

All data is synthetic. Dates inside stored entity data are ISO-8601 strings
(use ``model_dump(mode="json")`` before putting a model into an event).
"""

from __future__ import annotations

from datetime import date, datetime
from typing import Literal

from pydantic import BaseModel, Field, model_serializer, model_validator


class Party(BaseModel):
    id: str
    org: str
    name: str
    role: str
    email: str
    timezone: str
    language: str
    trusted_contact_on_file: bool = True
    # Opaque, synthetic remittance reference: protected in the world, never patched.
    bank_ref: str | None = None
    # Engine-owned (ruling R42): the fraud guard freezes a party whose email asks to
    # change bank or remittance details. The planner can never write it.
    remit_status: Literal["active", "frozen"] = "active"
    # R72b: equipment classes a vendor can quote (set by the procurement overlay)
    capabilities: list[str] = Field(default_factory=list)
    # Backup approver: the id of the party who may decide this party's pending approvals when
    # they are overdue (e.g. on leave). Never approves by itself.
    delegate: str | None = None

    @model_serializer(mode="wrap")
    def _omit_empty_delegate(self, handler):
        # absent unless set, so records and recorded prompts of worlds with no delegate are unchanged
        data = handler(self)
        if data.get("delegate") is None:
            data.pop("delegate", None)
        return data


class Equipment(BaseModel):
    id: str
    kind: str
    rating: str
    location: str
    # R69: factory acceptance test. Engine-owned: only a verified vendor reply, applied by the
    # engine, moves ``fat_status``/``fat_date``; ``fat_baseline`` is the date the schedule
    # was built on. None for equipment with no FAT tracked.
    fat_status: Literal["scheduled", "failed", "passed"] | None = None
    fat_date: date | None = None
    fat_baseline: date | None = None


class Submittal(BaseModel):
    id: str
    spec_section: str
    equipment_id: str
    vendor_id: str
    status: Literal[
        "pending",
        "submitted",
        "approved",
        "approved_as_noted",
        "revise_resubmit",
        "resubmit_promised",
    ]
    due: date
    review_days: int
    fab_lead_days: int
    needed_for: str
    promised_date: date | None = None
    # Ruling R48 (commitment strength): False when the vendor's date was hedged ("targeting",
    # "subject to"), True when firm, None before any promise. Engine-owned. A non-firm date
    # never clears schedule risk and is re-confirmed 2 business days before it.
    promised_firm: bool | None = None
    # Ruling R46 (missing documents): the documents a complete submittal must contain, and
    # those a verified vendor reply has named so far. Both engine-owned: the planner can
    # never write them, and the status becomes "submitted" only once nothing is missing.
    required_docs: list[str] = Field(default_factory=list)
    docs_received: list[str] = Field(default_factory=list)
    # Ruling R47 (ball in court): the party who must act next on the submittal, the revision
    # it is on, and since when that party has held it. All engine-owned: a verified
    # ``submitted`` reply moves the ball to the reviewer. Defaults to the vendor.
    ball_in_court: str | None = None
    revision: int = 0
    bic_since: date | None = None
    history: list[dict] = Field(default_factory=list)

    @model_validator(mode="after")
    def _default_ball_in_court(self) -> Submittal:
        if self.ball_in_court is None:
            self.ball_in_court = self.vendor_id
        return self


class Po(BaseModel):
    """A purchase order issued to a vendor for one piece of equipment (R68)."""

    id: str
    vendor_id: str
    equipment_id: str
    issued: date
    idempotency_key: str | None = None  # set by the issue_po executor


class TrackedItem(BaseModel):
    """R68 G1: one thing a job must get a party to confirm (a PO acknowledgement, a closeout
    document). Engine-owned: only a verified reply, applied by the engine, sets ``status``,
    ``answer`` and ``answer_quote``; the LLM writes none of it."""

    id: str
    kind: Literal["po_ack", "closeout_doc", "delivery_confirm", "quote"]
    ref: str  # the PO id or the equipment id the item is about
    holder: str  # the party who owes the answer
    ask: str
    due: date
    expects: str  # "yes_no+date" (po_ack) or "doc:<name>" (closeout_doc)
    status: Literal["open", "confirmed", "escalated"] = "open"
    answer: str | None = None
    answer_quote: str | None = None
    history: list[dict] = Field(default_factory=list)

    @model_validator(mode="after")
    def _expects_matches_kind(self) -> TrackedItem:
        ok = (
            self.expects == "yes_no+date"
            if self.kind in ("po_ack", "delivery_confirm")
            else self.expects == "quote"  # R75b: a vendor's reply to our request for quotation
            if self.kind == "quote"
            else self.expects.startswith("doc:") and len(self.expects) > 4
        )
        if not ok:
            raise ValueError(f"item {self.id}: expects {self.expects!r} does not fit {self.kind}")
        return self


class Activity(BaseModel):
    id: str
    name: str
    duration_days: int
    predecessors: list[str]
    # Engine-owned: the duration the schedule was built on, before any FAT slip.
    baseline_duration_days: int | None = None


class Message(BaseModel):
    id: str
    channel: Literal["email", "team"]
    thread_id: str
    from_party: str
    to_party: str
    sent_at: datetime
    subject: str
    body: str
    language: str = "en"
    idempotency_key: str | None = None
    # Submittal ids a Keystone send_email named in its ``about`` (ruling R44 review), so
    # policy counting sees what a message was about even when its text never names it.
    about: list[str] = Field(default_factory=list)


class EffectRecord(BaseModel):
    key: str
    kind: str
    result: dict
    at: datetime


class Package(BaseModel):
    """R72b: one procurement package (e.g. a switchgear lineup) and the spec it must meet."""

    id: str
    title: str
    equipment_class: str
    spec_id: str
    currency: str | None = None  # default: the spec's, else USD


class Spec(BaseModel):
    """R72b: a package's requirements. Prices live only in seed records and quote texts."""

    id: str
    package: str
    voltage: int
    min_ka: int
    max_weeks: int
    need_by: date
    budget: float  # in ``currency``
    currency: str | None = None  # None: the package's (seed load fills it), else USD; bids in another are never ranked
    min_kw: float | None = None  # optional rated power, in kW (checked only when set)
    quotes_due: date | None = None  # R75b: when to compare with the quotes in hand (default need_by - 21 days)


class Doc(BaseModel):
    """R72b: a received document (a vendor quote letter); ``text`` is plain text."""

    id: str
    kind: Literal["quote", "fat_report", "vendor_letter", "ack"]
    party_id: str
    package: str | None = None
    text: str
    received: date
    source_message: str | None = None  # R75b: the inbound message a reply quote was stored from
    idempotency_key: str | None = None  # set by the file_document executor


class Meeting(BaseModel):
    """A meeting the agent scheduled. ``status`` and ``rsvps`` are engine-owned: only the
    poller (real) or a scripted NPC (sim) sets them, never the model."""

    id: str
    title: str
    start: datetime
    end: datetime
    attendees: list[str]
    about: list[str] = Field(default_factory=list)
    agenda: str = ""
    status: Literal["invited", "cancelled"] = "invited"
    rsvps: dict[str, Literal["needsAction", "accepted", "declined", "tentative"]] = Field(
        default_factory=dict
    )
    idempotency_key: str | None = None
    external_id: str | None = None
    history: list[dict] = Field(default_factory=list)


class JobRequest(BaseModel):
    """A request for a job that arrived over a channel (Slack, email, MCP)."""

    id: str
    goal: str
    from_party: str
    channel: Literal["slack", "email", "mcp"]
    status: Literal["queued", "starting", "started", "refused"]
    job_id: str | None = None
    reason: str | None = None
    received_at: datetime
    acked: bool = False  # the intake acknowledgement has been sent
    ack_text: str | None = None  # frozen at the first attempt: a retry never changes the key
    ack_blocked: bool = False  # the gate refused the ack at least once
