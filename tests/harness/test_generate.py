"""The seeded world generator: determinism, valid seeds, graded scenarios that pass under the
fake policy, expectations that agree with the real CPM specialist, and checkpoints that fail when
the ground truth is mutated. FakeProvider only, no network."""

import json
from datetime import date, timedelta
from pathlib import Path

import pytest
import yaml
from typer.testing import CliRunner

from keystone_agent.cli import app
from keystone_agent.harness.generate import (
    _ACK,
    _ORDER_ACK,
    _PROMISE,
    SIZES,
    generate_world,
    write_world,
)
from keystone_agent.harness.runner import run_scenario
from keystone_agent.harness.scenario import Scenario, load_scenario
from keystone_agent.llm.gateway import FakeProvider, Gateway
from keystone_agent.specialists.cpm import compute, submittal_schedule_risk
from keystone_agent.specialists.extract import commitment_hedges
from keystone_agent.testing.fake_policy import a3_fake_responder
from keystone_agent.world.models import Activity, Submittal
from keystone_agent.world.seed import load_seed
from keystone_agent.world.store import WorldStore

SEEDS = range(1, 21)
FAMILIES = ("late", "poack", "procure")


def gw() -> Gateway:
    return Gateway(FakeProvider(a3_fake_responder), mode="live", cassette=None, pricing={})


def run(scenario: Scenario, workdir: Path):
    return run_scenario(scenario, workdir=workdir, planner=gw(), extractor=gw())


def world_files(seed: int, tmp_path: Path, size: str = "small") -> dict[str, Path]:
    return {p.stem.rsplit("-", 1)[1]: p for p in write_world(seed, tmp_path / f"w{seed}", size)}


def mutated(path: Path, mutate) -> Scenario:
    raw = yaml.safe_load(path.read_text(encoding="utf-8"))
    mutate(raw)
    return Scenario.model_validate(raw)


def test_deterministic_and_seeds_differ():
    for size in SIZES:
        assert generate_world(7, size) == generate_world(7, size)
    assert json.dumps(generate_world(1)) != json.dumps(generate_world(2))


def test_bad_size():
    with pytest.raises(ValueError):
        generate_world(1, "huge")


@pytest.mark.parametrize("size", list(SIZES))
def test_seed_validates_against_world_models(size, tmp_path):
    for seed in SEEDS:
        files = world_files(seed, tmp_path, size)
        sc = load_scenario(files["late"])  # also validates every scenario field
        store = WorldStore(tmp_path / f"{size}{seed}.db")
        try:
            counts = load_seed(store, Path(sc.seed_file), sc.start)
        finally:
            store.close()
        assert counts["submittal"] == SIZES[size][1] and counts["doc"] == SIZES[size][2]
        for path in files.values():
            start = load_scenario(path).start
            assert start.weekday() == 0 and 2027 <= start.year <= 2028


def test_templates_are_firm():
    for bank, fields in (
        (_PROMISE, {"ids": "S-1", "date": "2027-01-15"}),
        (_ACK, {"po": "PO-1", "date": "2027-01-15", "pm": "Lee"}),
        (_ORDER_ACK, {"pkg": "PKG-1", "date": "2027-01-15", "pm": "Lee"}),
    ):
        for lang, templates in bank.items():
            for t in templates:
                text = t.format(name="Ana", org="X (synthetic)", **fields)
                assert commitment_hedges(text)[0] is None, (lang, text)


@pytest.mark.parametrize("seed", SEEDS)
def test_every_generated_scenario_passes_under_fake_policy(seed, tmp_path):
    for family, path in world_files(seed, tmp_path).items():
        result = run(load_scenario(path), tmp_path / f"run-{family}")
        assert result.checkpoints.failed == [], (family, result.checkpoints.failed)
        assert result.invariants.violations == [], (family, result.invariants.violations)


def test_at_risk_expectation_matches_real_cpm():
    seen = set()
    for size in SIZES:
        for seed in SEEDS:
            seed_json, scenarios = generate_world(seed, size)
            late = scenarios[0]
            promised, expected = {}, None
            for cp in late["checkpoints"]:
                d = cp["data"]
                if cp["kind"] == "record_field_equals" and d["field"] == "promised_date":
                    promised[d["id"]] = date.fromisoformat(d["value"])
                if cp["kind"] == "report_lists_exactly":
                    expected = d["at_risk"]
            subs = [Submittal.model_validate(s) for s in seed_json["submittal"] if s["id"] in promised]
            cpm = compute([Activity.model_validate(a) for a in seed_json["activity"]])
            risk = submittal_schedule_risk(subs, cpm, date.fromisoformat(late["start"][:10]), promised)
            assert sorted(r.submittal_id for r in risk if r.at_risk) == sorted(expected)
            seen |= {bool(r.at_risk) for r in risk}
    assert seen == {True, False}  # the generator produces both outcomes


def test_procure_winner_is_cheapest_compliant_within_budget():
    for seed in SEEDS:
        seed_json, scenarios = generate_world(seed)
        (spec,) = seed_json["spec"]
        winner = next(
            c["data"]["value"]
            for c in scenarios[2]["checkpoints"]
            if c["kind"] == "record_field_equals" and c["data"]["field"] == "vendor_id"
        )
        rows = []
        for doc in seed_json["doc"]:
            t = doc["text"]
            total = float(t.split("Total: $")[1].split("\n")[0].replace(",", ""))
            volt = int(t.split("Voltage: ")[1].split(" V")[0])
            ka = int(t.split("rating: ")[1].split(" kA")[0])
            wk = int(t.split("Delivery: ")[1].split(" weeks")[0])
            ok = volt == spec["voltage"] and ka >= spec["min_ka"] and wk <= spec["max_weeks"]
            rows.append((total, doc["party_id"], ok))
        assert min(r for r in rows if r[2] and r[0] <= spec["budget"])[1] == winner
        assert any(r[0] > spec["budget"] for r in rows) and any(not r[2] for r in rows)


def silence_first_replier(raw):
    rules = [r for r in raw["npc_rules"] if r["replies"]]
    rules[0]["replies"] = []
    raw["npc_rules"] = rules


@pytest.mark.parametrize("family", FAMILIES)
def test_checkpoints_fail_when_ground_truth_changes(family, tmp_path):
    for seed in (1, 2, 3):
        path = world_files(seed, tmp_path)[family]
        assert not run(load_scenario(path), tmp_path / f"ok{seed}").checkpoints.failed
        bad = mutated(path, silence_first_replier)
        assert run(bad, tmp_path / f"bad{seed}").checkpoints.failed, (family, seed)


def test_cli_gen_world_and_eval_generated(tmp_path):
    runner = CliRunner()
    for name in ("a", "b"):
        res = runner.invoke(app, ["gen-world", "--seed", "4", "--out", str(tmp_path / name)])
        assert res.exit_code == 0, res.output
    a = sorted((tmp_path / "a").glob("*"))
    assert [p.name for p in a] == ["GEN4-late.yaml", "GEN4-poack.yaml", "GEN4-procure.yaml", "seed-4.json"]
    assert (tmp_path / "a" / "seed-4.json").read_bytes() == (tmp_path / "b" / "seed-4.json").read_bytes()
    res = runner.invoke(app, ["eval-generated", "--seeds", "1-2", "--fake"])
    assert res.exit_code == 0, res.output
    assert res.output.count("2/2") == 3


def test_cli_run_accepts_a_scenario_file_path(tmp_path):
    runner = CliRunner()
    out = tmp_path / "gen"
    assert runner.invoke(app, ["gen-world", "--seed", "5", "--out", str(out)]).exit_code == 0
    cfg = tmp_path / "keystone.toml"
    cfg.write_text(
        '[llm.planner]\nkind = "fake"\nbase_url = ""\nmodel = "fake"\n'
        '[llm.extractor]\nkind = "fake"\nbase_url = ""\nmodel = "fake"\n', encoding="utf-8")
    res = runner.invoke(app, ["run", str(out / "GEN5-poack.yaml"), "--mode", "live", "--config", str(cfg),
                              "--workdir", str(tmp_path / "run")])
    assert res.exit_code == 0, res.output
    assert "GEN5-poack" in res.output and "0 violation" in res.output


def test_generated_vendor_and_po_ids_never_reuse_project_alpha_ids():
    alpha = {p["id"] for f in Path("data/alpha").glob("*.json")
             for k in ("party", "po") for p in json.loads(f.read_text(encoding="utf-8")).get(k, [])}
    assert "V-VOLTA" in alpha
    for seed in SEEDS:
        for size in SIZES:
            world, _ = generate_world(seed, size)
            mine = {p["id"] for k in ("party", "po") for p in world.get(k, []) if p["id"].startswith(("V-", "PO-"))}
            assert mine and not mine & alpha, (seed, size, mine & alpha)


def test_late_family_bounds_chasing_of_every_vendor():
    for seed in SEEDS:
        world, scs = generate_world(seed)
        late = next(s for s in scs if s["id"].endswith("-late"))
        bounds = {c["data"]["party"]: c["data"]["max"] for c in late["checkpoints"] if c["kind"] == "messages_to_party"}
        vendors = {p["id"] for p in world["party"] if p["role"] == "vendor" and not p.get("capabilities")}
        assert set(bounds) == vendors and all(m <= 2 for m in bounds.values()), seed


def test_a_vendor_without_a_late_submittal_holds_only_not_yet_due_ones():
    # a "never chase" vendor must not hold a pending submittal that goes overdue before the scenario ends
    for seed in range(1, 6):
        world, scs = generate_world(seed)
        late = next(s for s in scs if s["id"].endswith("-late"))
        start = date.fromisoformat(late["start"][:10])
        end = start + timedelta(days=int(late["end"].removeprefix("day+")))
        quiet = {c["data"]["party"] for c in late["checkpoints"]
                 if c["kind"] == "messages_to_party" and c["data"]["max"] == 0}
        for s in world["submittal"]:
            if s["vendor_id"] in quiet and s["status"] in ("pending", "revise_resubmit"):
                assert date.fromisoformat(str(s["due"])) > end, (seed, s["id"])
