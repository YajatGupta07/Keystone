"""P6 XER and MS Project XML schedules into Activity lists, and the import CLI around them."""
import json
from pathlib import Path

import pytest
from typer.testing import CliRunner

from keystone_agent.cli import app
from keystone_agent.importer import ImportErrors
from keystone_agent.schedule_import import merge_schedule, read_msp_xml, read_schedule, read_xer
from keystone_agent.specialists.cpm import compute

FIX = Path(__file__).parent / "fixtures"
runner = CliRunner()
XER_HEAD = "%T\tTASK\n%F\ttask_id\ttask_code\ttask_name\ttarget_drtn_hr_cnt\n"
PRED_HEAD = "%T\tTASKPRED\n%F\ttask_id\tpred_task_id\tpred_type\tlag_hr_cnt\n"


def _xer(tmp_path, tasks: str, preds: str = "") -> Path:
    f = tmp_path / "p.xer"
    f.write_text(XER_HEAD + tasks + (PRED_HEAD + preds if preds else ""))
    return f


def test_xer_durations_links_and_cpm():
    acts = read_xer(FIX / "plan.xer")
    assert [(a.id, a.duration_days, a.predecessors) for a in acts] == [
        ("A100", 10, []), ("A200", 5, ["A100"]), ("A300", 5, ["A200"]), ("A400", 0, ["A300"])]  # 36h -> 5d; remain used when no target
    r = compute(acts)
    assert r.finish == 20 and r.critical == {"A100", "A200", "A300", "A400"}


def test_msp_xml_skips_summary_and_matches_xer():
    acts = read_msp_xml(FIX / "plan.xml")
    assert [(a.id, a.duration_days, a.predecessors) for a in acts] == [
        ("T1", 10, []), ("T2", 5, ["T1"]), ("T3", 5, ["T2"]), ("T4", 0, ["T3"])]
    assert compute(acts).finish == 20


def test_non_fs_or_lagged_links_are_refused_and_listed(tmp_path):
    f = _xer(tmp_path, "%R\t1\tA\tOne\t8\n%R\t2\tB\tTwo\t8\n%R\t3\tC\tThree\t8\n",
             "%R\t2\t1\tPR_SS\t0\n%R\t3\t2\tPR_FS\t16\n")
    with pytest.raises(ImportErrors) as e:
        read_xer(f)
    assert "A -> B: SS" in str(e.value) and "B -> C: FS with lag 16h" in str(e.value)


def test_msp_ss_and_lag_refused(tmp_path):
    f = tmp_path / "p.xml"
    f.write_text((FIX / "plan.xml").read_text().replace(
        "<PredecessorUID>1</PredecessorUID><Type>1</Type><LinkLag>0</LinkLag>",
        "<PredecessorUID>1</PredecessorUID><Type>3</Type><LinkLag>4800</LinkLag>"))
    with pytest.raises(ImportErrors, match=r"T1 -> T2: SS with lag 8h"):
        read_msp_xml(f)


def test_unknown_task_and_cycle_and_duplicates(tmp_path):
    with pytest.raises(ImportErrors, match="task_id 9 is not a task"):
        read_xer(_xer(tmp_path, "%R\t1\tA\tOne\t8\n", "%R\t1\t9\tPR_FS\t0\n"))
    with pytest.raises(ImportErrors, match="cycle detected"):
        read_xer(_xer(tmp_path, "%R\t1\tA\tOne\t8\n%R\t2\tB\tTwo\t8\n", "%R\t2\t1\tPR_FS\t0\n%R\t1\t2\tPR_FS\t0\n"))
    with pytest.raises(ImportErrors, match="duplicate task_code"):
        read_xer(_xer(tmp_path, "%R\t1\tA\tOne\t8\n%R\t2\tA\tTwo\t8\n"))
    with pytest.raises(ImportErrors, match="no duration"):
        read_xer(_xer(tmp_path, "%R\t1\tA\tOne\t\n"))
    with pytest.raises(ImportErrors, match="no TASK table"):
        read_xer(_write(tmp_path, "%T\tPROJECT\n"))


def _write(tmp_path, text):
    f = tmp_path / "x.xer"
    f.write_text(text)
    return f


def test_msp_link_to_summary_task_is_refused(tmp_path):
    f = tmp_path / "p.xml"
    f.write_text((FIX / "plan.xml").read_text().replace("<PredecessorUID>1</PredecessorUID><Type>1", "<PredecessorUID>0</PredecessorUID><Type>1"))
    with pytest.raises(ImportErrors, match="T0 is not a task"):
        read_msp_xml(f)


def test_msp_rejects_entities_and_bad_files(tmp_path):
    f = tmp_path / "p.xml"
    f.write_text('<!DOCTYPE x [<!ENTITY a "b">]><Project/>')
    with pytest.raises(ImportErrors, match="DOCTYPE"):
        read_msp_xml(f)
    f.write_text("<Project><Tasks></Project>")
    with pytest.raises(ImportErrors, match="not valid XML"):
        read_msp_xml(f)
    f.write_text("<Project><Tasks><Task><UID>1</UID><Name>x</Name><Duration>soon</Duration></Task></Tasks></Project>")
    with pytest.raises(ImportErrors, match="not like PT16H0M0S"):
        read_msp_xml(f)
    with pytest.raises(ImportErrors, match=r"\.xer .* \.xml"):
        read_schedule(tmp_path / "plan.mpp")


def test_merge_checks_needed_for():
    acts = read_xer(FIX / "plan.xer")
    seed = {"submittal": [{"id": "S1", "needed_for": "A300"}, {"id": "S2", "needed_for": "Z9"}, {"id": "S3", "needed_for": ""}]}
    with pytest.raises(ImportErrors) as e:
        merge_schedule(seed, acts)
    assert "S2 -> 'Z9'" in str(e.value) and "S3 -> ''" in str(e.value) and "S1" not in str(e.value)
    ok = merge_schedule({"submittal": [{"id": "S1", "needed_for": "A300"}]}, acts)
    assert [a["id"] for a in ok["activity"]] == ["A100", "A200", "A300", "A400"]
    with pytest.raises(ImportErrors, match="already has activity"):
        merge_schedule({"activity": [{"id": "x"}]}, acts)


LOG = ("Submittal No.,Vendor,Email,Due Date,Needed For\n"
       "SW-1,Northwind (fictional),a@example.test,2027-01-20,A300\n")


def test_cli_log_plus_schedule(tmp_path):
    log, out = tmp_path / "log.csv", tmp_path / "seed.json"
    log.write_text(LOG)
    r = runner.invoke(app, ["import", str(log), "--schedule", str(FIX / "plan.xer"), "--out", str(out)])
    assert r.exit_code == 0, r.output
    seed = json.loads(out.read_text())
    assert seed["submittal"][0]["needed_for"] == "A300" and len(seed["activity"]) == 4
    from datetime import datetime

    from keystone_agent.world.seed import load_seed
    from keystone_agent.world.store import WorldStore
    assert load_seed(WorldStore(tmp_path / "w.db"), out, datetime(2027, 1, 11, 9, 0))["activity"] == 4


def test_cli_bad_needed_for_lists_them(tmp_path):
    log = tmp_path / "log.csv"
    log.write_text(LOG.replace("A300", "NOPE"))
    r = runner.invoke(app, ["import", str(log), "--schedule", str(FIX / "plan.xml"), "--out", str(tmp_path / "s.json")])
    assert r.exit_code == 2 and "SW-1 -> 'NOPE'" in r.output


def test_cli_needed_for_without_schedule_is_ignored_not_dangling(tmp_path):
    log, out = tmp_path / "log.csv", tmp_path / "seed.json"
    log.write_text(LOG)
    r = runner.invoke(app, ["import", str(log), "--out", str(out)])
    assert r.exit_code == 0 and "no --schedule" in r.output
    assert json.loads(out.read_text())["submittal"][0]["needed_for"] == ""


def test_cli_schedule_alone_prints_seed_json():
    r = runner.invoke(app, ["import", "--schedule", str(FIX / "plan.xer")])
    assert r.exit_code == 0 and [a["id"] for a in json.loads(r.output)["activity"]] == ["A100", "A200", "A300", "A400"]
    assert runner.invoke(app, ["import"]).exit_code != 0
