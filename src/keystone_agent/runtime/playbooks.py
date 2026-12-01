"""Playbooks as data (R72a P1): one YAML file per job Keystone knows how to run.

A playbook only DESCRIBES and routes an existing code path (``steps`` document what the code
runs); it adds no behaviour. ``route`` says which path: the submittal log, the FAT watch, or the
tracked-item chase runner (``items``, with a jobspec ``primitive``), the procurement
conductor (``procure``, R72c), or a composed plan a human approved once (``compose``, R72d:
its ``steps`` carry ``slots`` and are the plan itself; the file is written by the engine).
"""

from __future__ import annotations

import hashlib
import re
from functools import lru_cache
from pathlib import Path
from typing import Literal

import yaml
from pydantic import BaseModel, Field, ValidationError, model_validator

__all__ = ["Playbook", "content_words", "default_playbooks", "learned_playbook", "load_playbooks"]

PLAYBOOK_DIR = Path(__file__).resolve().parents[3] / "playbooks"


class Step(BaseModel):
    specialist: str
    on: str = ""
    slots: dict[str, str] = Field(default_factory=dict)  # compose steps only


class Playbook(BaseModel):
    id: str
    title: str
    verbs: list[str] = Field(default_factory=list)  # action words the router looks for
    nouns: list[str] = Field(default_factory=list)  # object words; both are needed for a rule match
    route: Literal["submittal", "fat", "items", "procure", "compose"]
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


def load_playbooks(directory: Path = PLAYBOOK_DIR, learned_dir: Path | None = None) -> dict[str, Playbook]:
    """Every ``*.yaml`` under ``directory`` plus ``learned_dir`` (none by default, so the repo's
    own ``learned/`` never leaks into a run or test), by id; any bad file raises."""
    out: dict[str, Playbook] = {}
    files = list(Path(directory).glob("*.yaml"))
    if learned_dir is not None:
        files += Path(learned_dir).glob("*.yaml")
    for path in sorted(files):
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


# Words that carry no meaning for matching a goal again (R72d). Small on purpose.
STOP_WORDS = frozenset(
    ["the", "and", "for", "with", "which", "that", "this", "these", "those", "into", "from", "all", "any", "each", "every", "please", "our", "are", "was", "were", "been", "its", "their", "them", "then", "than", "also", "about", "against", "over", "under", "who", "what", "when", "where", "how", "can", "could", "should", "would", "will", "shall", "has", "have", "had", "not", "but", "out", "off"]
)


def content_words(goal: str) -> list[str]:
    """The goal's distinct lowercase words of 3+ letters (or any number) that are not
    stop-words, in order: "Check the 480 V switchgear quotes" -> check, 480, switchgear, quotes."""
    words = re.findall(r"[a-z0-9]+(?:-[a-z0-9]+)*", goal.lower())
    keep = [w for w in words if w not in STOP_WORDS and (len(w) >= 3 or w.isdigit())]
    return list(dict.fromkeys(keep))


def learned_playbook(goal: str, steps: list[tuple[str, dict[str, str], int]]) -> dict | None:
    """The data of a learned ``compose`` playbook, or None when the goal has too few content
    words to match safely. The first content word (the action of an imperative goal) is the
    verb, the rest are nouns; a later goal matches only when ALL of them appear. Slots are
    stored as approved (a learned plan stays on the records it was approved for)."""
    words = content_words(goal)
    if len(words) < 3:
        return None
    digest = hashlib.sha256(goal.encode("utf-8")).hexdigest()[:6]
    return {
        "id": f"learned-{'-'.join(words[:5])}-{digest}",
        "title": " ".join(goal.split())[:80],
        "verbs": words[:1],
        "nouns": words[1:],
        "route": "compose",
        "steps": [{"specialist": n, "slots": dict(sl)} for n, sl, _ in steps],
        "tiers": {n: t for n, _, t in steps},
        "status": "learned",
    }
