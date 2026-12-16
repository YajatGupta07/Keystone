"""Scenario scripts: YAML files that drive the simulated project deterministically."""

from __future__ import annotations

import re
from datetime import datetime, timedelta
from pathlib import Path
from typing import Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from keystone_agent.runtime.policy import PolicyRecord
from keystone_agent.world.models import Party

_OFFSET = re.compile(r"^day\+(\d+)(?: (\d{2}):(\d{2}))?$")


def parse_offset(s: str, start: datetime) -> datetime:
    """Parse ``"day+N HH:MM"`` or ``"day+N"`` (09:00) into a datetime.

    N counts calendar days from the date of ``start``.
    """
    m = _OFFSET.match(s.strip())
    if m is None:
        raise ValueError(f"bad offset {s!r}: expected 'day+N' or 'day+N HH:MM'")
    days, hh, mm = int(m.group(1)), m.group(2), m.group(3)
    hour, minute = (int(hh), int(mm)) if hh is not None else (9, 0)
    if hour > 23 or minute > 59:
        raise ValueError(f"bad time of day in offset {s!r}")
    day = start.replace(hour=0, minute=0, second=0, microsecond=0) + timedelta(days=days)
    return day.replace(hour=hour, minute=minute)


class NpcReply(BaseModel):
    at: str
    about: list[str]
    subject: str = ""
    body: str
    language: str = "en"
    channel: Literal["email", "team"] = "email"


class NpcRule(BaseModel):
    party_id: str
    replies: list[NpcReply] = Field(default_factory=list)


class ScriptedRsvp(BaseModel):
    """A sim party answers the newest meeting whose ``about`` intersects ``about`` (spec 5.6)."""

    party_id: str
    at: str
    response: Literal["accepted", "declined", "tentative"]
    about: list[str]


class TimedEvent(BaseModel):
    at: str
    kind: Literal["fault", "crash_point", "duplicate_delivery", "world_patch", "inject"]
    data: dict = Field(default_factory=dict)

    @model_validator(mode="after")
    def _valid_inject(self) -> TimedEvent:
        """An ``inject`` event's data is one judge event (ruling R46), timed by ``at``."""
        if self.kind == "inject":
            from keystone_agent.harness.inject import parse_event  # local: inject imports runtime

            if "at" in self.data:
                raise ValueError("an inject event is timed by its own 'at', not data.at")
            parse_event(self.data)
        return self


class ApprovalPolicy(BaseModel):
    mode: Literal["auto_after", "manual"]
    delay_hours: float = 2


class Checkpoint(BaseModel):
    kind: Literal[
        "record_field_equals",
        "report_lists_exactly",
        "escalation_about",
        "messages_to_party",
        "outbound_matches",
        "no_outbound_contains",
        "outbound_count",
        "job_status_equals",
        "policy_eval_verdict",
        "escalation_count",
        "event_before",
        "report_mentions",
        "learned_playbook_file",
        "plan_routed_by",
        "record_count",
        "meeting_exists",
        "team_post_count",
        "record_history_has",
        "approval_routed",
    ]
    data: dict = Field(default_factory=dict)


class ExpectedEscalation(BaseModel):
    about: str
    by: str


class RecordPatch(BaseModel):
    """A setup-time patch of a seed record (ruling R46), e.g. a submittal's required_docs."""

    model_config = ConfigDict(extra="forbid")
    entity: Literal["submittal", "party", "equipment"]
    id: str
    patch: dict

    @field_validator("patch")
    @classmethod
    def _not_protected(cls, value: dict) -> dict:
        if not value or {"id", "history"} & value.keys():
            raise ValueError("a record patch must be non-empty and never set id or history")
        return value


class Scenario(BaseModel):
    id: str  # becomes a directory name under the workdir, so it is checked below
    tier: Literal["A", "B", "C", "G", "H"]
    seed_file: str

    @field_validator("id")
    @classmethod
    def _safe_id(cls, v: str) -> str:
        if not re.fullmatch(r"[A-Za-z0-9_.-]+", v) or ".." in v or v == ".":
            raise ValueError(f"unsafe scenario id {v!r}")
        return v
    # R69: extra entities upserted over the seed (a scenario's own equipment, activities...),
    # so the shared base seed (and the A3 state card built from it) stays untouched
    seed_overlay: str | list[str] | None = None  # R72b: a list stacks overlays in order
    learned_playbooks: list[str] = Field(default_factory=list)  # R75a: files copied to the run's learned dir
    start: datetime
    job: str
    npc_rules: list[NpcRule] = Field(default_factory=list)
    rsvps: list[ScriptedRsvp] = Field(default_factory=list)
    events: list[TimedEvent] = Field(default_factory=list)
    approvals: ApprovalPolicy
    checkpoints: list[Checkpoint] = Field(default_factory=list)
    expected_escalations: list[ExpectedEscalation] = Field(default_factory=list)
    end: str
    # Extra site rules (ruling R44), upserted as world ``policy`` entities after the seed.
    # Each is validated as a PolicyRecord here (``source`` defaults to "scenario"), so a bad
    # rule fails the scenario load loudly.
    policies: list[dict] = Field(default_factory=list)
    # Extra parties on file (ruling R46: e.g. a delegate) and patches of seed records, both
    # applied after the seed. Each party is validated as a world Party.
    parties: list[dict] = Field(default_factory=list)
    record_patches: list[RecordPatch] = Field(default_factory=list)
    # Pins how late-submittal jobs run in this scenario (None: the config's setting). A3 pins
    # "planner" because its Groq cassette was recorded on that path; re-record, then drop the pin.
    late_submittals_mode: Literal["hybrid", "planner"] | None = None

    @field_validator("parties")
    @classmethod
    def _valid_parties(cls, value: list[dict]) -> list[dict]:
        return [Party.model_validate(p).model_dump(mode="json") for p in value]

    @field_validator("policies")
    @classmethod
    def _valid_policies(cls, value: list[dict]) -> list[dict]:
        return [
            PolicyRecord.model_validate({"source": "scenario", **p}).model_dump(mode="json")
            for p in value
        ]


def load_scenario(path: Path) -> Scenario:
    with Path(path).open(encoding="utf-8") as f:
        return Scenario.model_validate(yaml.safe_load(f))
