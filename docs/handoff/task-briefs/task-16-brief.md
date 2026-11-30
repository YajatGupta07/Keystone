### Task 16: CLI, model bench and the first real recording

**Files:** Modify `src/buzzers_blaster/cli.py`. Create `src/buzzers_blaster/llm/bench.py`, `bench/prompts/*.json`, `cassettes/A3/seed-0.jsonl` (recorded). Test `tests/test_cli.py`.

**Interfaces:**
- Produces:
  - CLI `buzzers-blaster run SCENARIO_ID [--mode live|record|replay] [--crash-at STR] [--workdir PATH]`: prints checkpoint score, invariant violations, restarts and LLM calls with total latency and cost. Exit 0 if checkpoints pass and there are no violations, 1 otherwise, **2 on `ReplayMiss`/`LLMUnavailable`**, with the message `this job needs a model key: set BUZZERS_BLASTER_API_KEY or run with --mode live`.
  - `buzzers-blaster demo` = `run A3-late-submittals --mode replay`.
  - `buzzers-blaster serve [--http --port 8765]`.
  - `buzzers-blaster bench-models --models qwen3:14b,qwen3:8b,gpt-oss:20b`.
  - `bench_models(models: list[str], cases_dir: Path, base_url: str) -> list[BenchRow(model, valid_json_rate, field_accuracy, p50_latency_ms)]`

- [ ] **Step 1: Failing tests.**
  - `test_cli_replay_miss_exits_2`: an empty cassette dir gives exit 2 and the exact message.
  - `test_cli_run_fake_mode_exit_0`
- [ ] **Step 2:** Run. FAIL. Implement. Run. PASS. Commit `feat(cli): run/demo/serve/bench-models`.
- [ ] **Step 3 (manual, needs Yajat's OK):** `brew install ollama`, then `ollama pull qwen3:14b`, `ollama pull qwen3:8b` and `ollama pull gpt-oss:20b`. Expected: `ollama list` shows all three.
- [ ] **Step 4:** Create the bench cases: 10 extraction cases (the VOLTA and DYNAGEN bodies plus 8 synthetic variants in en/es/ja/hi with known dates, including one injection attempt) and 10 decide cases (state cards captured from the FakeProvider A3 run, with the expected action types and target ids). Run `uv run buzzers-blaster bench-models`, and write the table to `docs/model-bench.md`. Set the defaults in `buzzers_blaster.toml` to the best `valid_json_rate × field_accuracy` within a p50 latency ≤ 60 s.
- [ ] **Step 5:** `uv run buzzers-blaster run A3-late-submittals --mode record`. Expected: exit 0, 0 violations. If checkpoints fail with the real model, iterate on the prompts in Tasks 11–12 (not on tests), re-record, and note each change in `docs/model-bench.md`.
- [ ] **Step 6:** `uv run buzzers-blaster run A3-late-submittals --mode replay --crash-at after_execute:send_email#2`. Expected: exit 0 with 1 restart. Commit the cassette and `feat: first real-model recording of A3`.

