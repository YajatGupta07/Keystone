## Global Constraints

- Branch `yajat/connectors`. Commit after each green task. Commit messages: plain conventional commits, **no `Co-Authored-By` line** (Yajat's rule).
- Gates for every task: `uv run pytest -q -W error` and `uv run ruff check .` (line length 100). Never use the system Python.
- Repo hard rules 1–9 in `CLAUDE.md` hold for every line. Rule 9: tests never touch the network or a real model; adapters are tested with `httpx.MockTransport`, the engine with `testing/fake_connectors.FakeAdapter`.
- Rule 7: the model never writes `po` records, `activity.duration_days`, `activity.baseline_duration_days`, `meeting.rsvps`, `meeting.status`.
- Synthetic data only in the repo: `@example.test` addresses, fictional names. No token, real address or Slack id in any tracked file.
- No connector config ⇒ behaviour identical to today, except where B changes behaviour on purpose (spec 5.7).
- `tests/runtime/test_a3_prompt_hash.py` must pass unchanged in every task (the playbook planner's card is frozen, spec 5.5).
- Rulings are logged in `docs/handoff/build-ledger.md` starting at **R92**; each task that makes a ruling or changes a checkpoint adds a line there.
- Implementers: if a step conflicts with the code or the spec, stop and report the conflict; do not improvise (Opus answers, then you continue).

