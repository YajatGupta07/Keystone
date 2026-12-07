"""Load the synthetic Project Alpha seed into a WorldStore.

Every object is validated before anything is appended. ``policy`` objects are
``PolicyRecord``s (ruling R44), so a malformed rule fails the load loudly.
"""

from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path

from pydantic import BaseModel

from keystone_agent.runtime.policy import PolicyRecord
from keystone_agent.world.models import (
    Activity,
    Doc,
    Equipment,
    Package,
    Party,
    Po,
    Spec,
    Submittal,
    TrackedItem,
)
from keystone_agent.world.store import WorldStore

_MODELS: dict[str, type[BaseModel]] = {
    "party": Party,
    "equipment": Equipment,
    "activity": Activity,
    "submittal": Submittal,
    "policy": PolicyRecord,
    "po": Po,
    "item": TrackedItem,
    "package": Package,
    "spec": Spec,
    "doc": Doc,
}


def load_seed(store: WorldStore, path: Path, sim_time: datetime) -> dict[str, int]:
    """Validate every object in the seed file and append it as an entity_upsert.

    Returns the number of objects loaded per entity name.
    """
    raw = json.loads(Path(path).read_text(encoding="utf-8"))
    counts: dict[str, int] = {}
    validated = {
        entity: [model.model_validate(item) for item in raw.get(entity, [])]
        for entity, model in _MODELS.items()
    }
    pkg_cur = {p.id: p.currency for p in validated["package"]}
    for s in validated["spec"]:  # the spec's own currency wins, else its package's (else USD, by spec_currency)
        s.currency = s.currency or pkg_cur.get(s.package)
    for entity, objs in validated.items():
        for obj in objs:
            store.append(
                "entity_upsert",
                {"entity": entity, "id": obj.id, "data": obj.model_dump(mode="json")},
                sim_time,
                cause="seed",
            )
        counts[entity] = len(objs)
    return counts
