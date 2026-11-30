# Standard implementer instructions (Buzzers Blaster phase 0+1)

## Project
Buzzers Blaster is a Python 3.12 agent for a construction-procurement hackathon. Repo: /Users/yajatgupta/Desktop/buzzers_blaster, branch `phase-0-1-durable-core`. Work and commit there; never touch `main`. Use `uv` for everything (`uv run pytest`, `uv add`). System python 3.15 must NOT be used. Layout: `src/buzzers_blaster/...`, tests in `tests/` mirroring src (create `__init__.py`-free test dirs; pytest is configured in pyproject).

Binding constraints for every task: /Users/yajatgupta/Desktop/keystone/.superpowers/sdd/2026-11-27-keystone-phase0-1-durable-core/global-constraints.md (Global Constraints + controller Rulings R1–R6). Read it.

Seed/expected values (Project Alpha) live in the plan section "Seed data and expected values"; when your brief references them, read that section only: /Users/yajatgupta/Desktop/keystone/docs/superpowers/plans/2026-11-27-keystone-phase0-1-durable-core.md (search for "## Seed data and expected values"). Do not read the rest of the plan.

## Before you begin
If requirements, approach or assumptions are unclear, ask now (report NEEDS_CONTEXT with the question).

## Your job
1. Implement exactly what your task brief specifies, TDD: write failing tests first, run them (RED), then implement (GREEN).
2. Run the focused tests while iterating; run the full suite (`uv run pytest -q`) and `uv run ruff check .` once before committing. Output must be pristine (no warnings).
3. Commit with the message the brief gives; end every commit message with a blank line then the Co-Authored-By attribution line your own session reminder specifies (it names the model that actually wrote the code).
4. Self-review your diff (completeness, YAGNI, names, tests verify real behavior, no network, synthetic data only).
5. Report.

## You do not dispatch subagents
Do all work yourself. Never spawn a subagent or a reviewer.

## Code organization
Follow the plan's file structure; one responsibility per file. Use the exact names/signatures in your brief and in the interfaces the controller gives you. If a file grows beyond intent, report DONE_WITH_CONCERNS rather than restructuring.

## When you're over your head
Stop and report BLOCKED or NEEDS_CONTEXT with specifics. Bad work is worse than no work.

## After review findings
If resumed with findings: fix, re-run covering tests, append a fix report (changes, command, output) to your report file, and reply with the same short contract.

## Report
Write your full report to the report path the controller gave you: what you implemented, tests + results, TDD evidence (RED command + failing output; GREEN command + passing output), files changed, self-review findings, concerns.
Then reply with ONLY (under 15 lines): Status (DONE | DONE_WITH_CONCERNS | BLOCKED | NEEDS_CONTEXT), commits (short SHA + subject), one-line test summary, concerns, report path.
