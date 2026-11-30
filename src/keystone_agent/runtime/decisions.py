"""Schemas for what the model decides. Every LLM output is validated against these."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Literal

from pydantic import BaseModel, Field, field_validator


def _unit_confidence(v: object) -> object:
    """Real models sometimes give confidence on a 0-100 scale; 85 means 0.85 (values from
    2 to 100; 1.5 stays an error). Anything
    else is left for the range check to reject (and the repair loop to fix)."""
    if isinstance(v, int | float) and not isinstance(v, bool) and 2 <= v <= 100:
        return v / 100
    return v


class EvidenceRef(BaseModel):
    kind: Literal["message", "record", "activity", "document", "human", "computation"]
    id: str
    quote: str | None = None


class Action(BaseModel):
    """One proposed side effect or read.

    ``type`` is a plain string: the gate classifies it, and unknown types are Tier 2.
    Shapes by type (ruling R2):

    - ``send_email``: target ``{"party_id": str}``, args
      ``{"subject": str, "body": str, "about": list[str]}``
    - ``update_record``: target ``{"entity": str, "id": str}``, args ``{"patch": dict}``
    - ``note``: target ``{}``, args ``{"text": str}``
    - ``read``: target ``{"entity": str, "id": str}``
    """

    type: str
    step_id: str
    target: dict = Field(default_factory=dict)
    args: dict = Field(default_factory=dict)
    evidence: list[EvidenceRef] = Field(default_factory=list)
    confidence: float = Field(ge=0, le=1)
    rationale: str

    @field_validator("confidence", mode="before")
    @classmethod
    def _scale(cls, v: object) -> object:
        return _unit_confidence(v)


class WaitSpec(BaseModel):
    what: str
    until: datetime
    on_party: str | None = None

    @field_validator("until", mode="after")
    @classmethod
    def _naive(cls, v: datetime) -> datetime:
        """The sim clock is naive; a model's "…Z" / "+00:00" would crash comparisons."""
        return v if v.tzinfo is None else v.astimezone(UTC).replace(tzinfo=None)


class Escalation(BaseModel):
    about: str
    question: str
    options: list[str] = Field(default_factory=list)
    evidence: list[EvidenceRef] = Field(default_factory=list)
    confidence: float = Field(ge=0, le=1)
    reason: str

    @field_validator("confidence", mode="before")
    @classmethod
    def _scale(cls, v: object) -> object:
        return _unit_confidence(v)


class ReportLine(BaseModel):
    text: str
    evidence: list[EvidenceRef] = Field(default_factory=list)
    confidence: float = Field(ge=0, le=1)

    @field_validator("confidence", mode="before")
    @classmethod
    def _scale(cls, v: object) -> object:
        return _unit_confidence(v)


class Report(BaseModel):
    lines: list[ReportLine] = Field(default_factory=list)
    at_risk: list[str] = Field(default_factory=list)


class PlanStep(BaseModel):
    id: str
    description: str
    status: Literal["todo", "doing", "done", "blocked"]


class Plan(BaseModel):
    steps: list[PlanStep] = Field(default_factory=list)


class Decision(BaseModel):
    actions: list[Action] = Field(default_factory=list)
    waits: list[WaitSpec] = Field(default_factory=list)
    escalations: list[Escalation] = Field(default_factory=list)
    plan_diff: str | None = None
    done: bool = False
    report: Report | None = None
