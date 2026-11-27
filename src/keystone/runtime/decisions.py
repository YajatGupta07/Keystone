"""Schemas for what the model decides. Every LLM output is validated against these."""

from __future__ import annotations

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field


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


class WaitSpec(BaseModel):
    what: str
    until: datetime
    on_party: str | None = None


class Escalation(BaseModel):
    about: str
    question: str
    options: list[str] = Field(default_factory=list)
    evidence: list[EvidenceRef] = Field(default_factory=list)
    confidence: float = Field(ge=0, le=1)
    reason: str


class ReportLine(BaseModel):
    text: str
    evidence: list[EvidenceRef] = Field(default_factory=list)
    confidence: float = Field(ge=0, le=1)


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
