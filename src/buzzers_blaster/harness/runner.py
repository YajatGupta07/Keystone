"""Scenario runner: plays a whole scenario on the virtual clock, then grades it.

The stepping loop, crash/restart procedure and timer semantics live in
``buzzers_blaster.harness.simulation.Simulation`` (shared with the MCP host); ``run_scenario``
starts the scenario's job, steps it to the end and grades the outcome with
``check_invariants`` and ``evaluate_checkpoints``.
"""

from __future__ import annotations

from pathlib import Path

from pydantic import BaseModel

from buzzers_blaster.harness.checkpoints import CheckpointReport, evaluate_checkpoints
from buzzers_blaster.harness.invariants import InvariantReport, check_invariants
from buzzers_blaster.harness.scenario import Scenario
from buzzers_blaster.harness.simulation import REPO_ROOT, CrashHook, Simulation
from buzzers_blaster.llm.gateway import Gateway
from buzzers_blaster.runtime.state import JobState

__all__ = ["REPO_ROOT", "CrashHook", "RunResult", "grade", "run_scenario"]


class RunResult(BaseModel):
    job_id: str
    final_state: JobState
    invariants: InvariantReport
    checkpoints: CheckpointReport
    restarts: int
    llm_calls: list[dict]


def run_scenario(
    scenario: Scenario,
    *,
    workdir: Path,
    planner: Gateway,
    extractor: Gateway,
    crash_at: str | None = None,
    branch_id: str = "main",
    repo_root: Path | None = None,
) -> RunResult:
    """Run ``scenario`` to its end in ``workdir`` (world.db + ledger.db) and grade it.

    ``ReplayMiss`` / ``LLMUnavailable`` from the gateways propagate to the caller.
    """
    sim = Simulation(
        scenario,
        Path(workdir),
        planner,
        extractor,
        crash_at=crash_at,
        repo_root=repo_root,
        branch_id=branch_id,
    )
    try:
        sim.start_job()
        sim.step_until()
        return grade(sim)
    finally:
        sim.close()


def grade(sim: Simulation) -> RunResult:
    """Grade a simulation's job as it stands now."""
    llm_calls = [dict(record) for e in sim.ledger.events() for record in e.payload.get("llm", [])]
    return RunResult(
        job_id=sim.job_id,
        final_state=sim.engine.state(sim.job_id),
        invariants=check_invariants(sim.ledger, sim.store),
        checkpoints=evaluate_checkpoints(sim.scenario, sim.store, sim.ledger, sim.job_id),
        restarts=sim.restarts,
        llm_calls=llm_calls,
    )
