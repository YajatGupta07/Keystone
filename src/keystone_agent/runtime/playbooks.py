"""Playbooks as data (R72a P1): one YAML file per job Keystone knows how to run.

A playbook only DESCRIBES and routes an existing code path (``steps`` document what the code
runs); it adds no behaviour. ``route`` says which path: the submittal log, the FAT watch, or the
tracked-item chase runner (``items``, with a jobspec ``primitive``), or the procurement
conductor (``procure``, R72c).
"""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path
from typing import Literal

import yaml
from pydantic import BaseModel, Field, ValidationError, model_validator

__all__ = ["Playbook", "default_playbooks", "load_playbooks"]

PLAYBOOK_DIR = Path(__file__).resolve().parents[3] / "playbooks"


class Step(BaseModel):
    specialist: str
    on: str


class Playbook(BaseModel):
    id: str
    title: str
    verbs: list[str] = Field(default_factory=list)  # action words the router looks for
    nouns: list[str] = Field(default_factory=list)  # object words; both are needed for a rule match
    route: Literal["submittal", "fat", "items", "procure"]
    primitive: str | None = None
    item_kind: str | None = None
    steps: list[Step] = Field(default_factory=list)
    tiers: dict[str, int] = Field(default_factory=dict)
    status: Literal["builtin", "learned", "proposed"]

    @model_validator(mode="after")
    def _check(self) -> Playbook:
        from keystone_agent.runtime.jobspec import PRIMITIVES  # jobspec imports this module

        if any(m != m.lower() or not m for m in [*self.verbs, *self.nouns]):
            raise ValueError("verbs and nouns must be non-empty lowercase keywords")
        if self.route == "items":
            if self.primitive not in PRIMITIVES:
                raise ValueError(f"primitive {self.primitive!r} is not one of {', '.join(PRIMITIVES)}")
        elif self.primitive is not None:
            raise ValueError("primitive is only for route=items")
        return self


def load_playbooks(directory: Path = PLAYBOOK_DIR) -> dict[str, Playbook]:
    """Every ``*.yaml`` under ``directory`` (and ``learned/``), by id; any bad file raises."""
    out: dict[str, Playbook] = {}
    for path in sorted([*Path(directory).glob("*.yaml"), *Path(directory).glob("learned/*.yaml")]):
        try:
            pb = Playbook.model_validate(yaml.safe_load(path.read_text(encoding="utf-8")))
        except (ValidationError, yaml.YAMLError) as exc:
            raise ValueError(f"playbook {path.name}: {exc}") from exc
        if pb.id in out:
            raise ValueError(f"playbook {path.name}: duplicate id {pb.id!r}")
        out[pb.id] = pb
    return out


@lru_cache(maxsize=1)
def default_playbooks() -> dict[str, Playbook]:
    return load_playbooks()
