### Task 1: Project scaffold, config and CLI shell

**Files:** Create `pyproject.toml`, `buzzers_blaster.toml`, `src/buzzers_blaster/__init__.py`, `src/buzzers_blaster/config.py`, `src/buzzers_blaster/cli.py`, `.gitignore`, `README.md` (stub), `data/README.md`. Test `tests/test_config.py`, `tests/test_cli.py`.

**Interfaces:**
- Produces:
  - `Config` (pydantic) with `llm.planner: ProviderConfig`, `llm.extractor: ProviderConfig`, `pricing: dict[str, Price]`, `paths.data_dir`, `paths.cassette_dir`, `paths.run_dir`
  - `ProviderConfig(kind: Literal["openai_compat","fake"], base_url: str, model: str, api_key_env: str | None)`
  - `Price(input_per_mtok: float, output_per_mtok: float, source: str)`
  - `load_config(path: Path | None = None) -> Config`
  - `cli.app: typer.Typer`

- [ ] **Step 1:** With Yajat's OK, install tooling: `brew install uv`, then `uv init --package --name buzzers-blaster`, `uv python pin 3.12`, and add the dependencies from Global Constraints. Expected: `uv run python -V` prints `Python 3.12.x`.
- [ ] **Step 2: Write failing tests.**
  - `test_load_default_config`: the planner kind is `openai_compat`, the base_url is `http://localhost:11434/v1`, and `pricing == {}`.
  - `test_cli_help_lists_commands`: the `--help` output contains `run`, `demo`, `serve` and `bench-models`.
- [ ] **Step 3:** Run `uv run pytest tests/test_config.py tests/test_cli.py -v`. Expected: FAIL (import errors).
- [ ] **Step 4:** Implement `load_config` (tomllib + pydantic). The default `buzzers_blaster.toml` has the planner model `qwen3:14b`, the extractor `qwen3:8b`, both at `http://localhost:11434/v1`, and an empty `[pricing]`. The CLI commands are stubs that print "not implemented yet". `data/README.md` says every party, message and company is synthetic, and public documents are cited by URL.
- [ ] **Step 5:** Tests pass. `git init`, then commit `chore: scaffold buzzers-blaster project`.

