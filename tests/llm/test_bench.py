import json
import shutil
from pathlib import Path

from keystone.llm.bench import bench_models, load_cases
from keystone.llm.gateway import FakeProvider
from keystone.testing.fake_policy import a3_fake_responder

REPO = Path(__file__).resolve().parents[2]
ALL_IDS = ["S-262300-01", "S-262413-01", "S-263213-01"]

EXTRACT_CASE = {
    "kind": "extract",
    "name": "tiny-extract",
    "input": {
        "message": {
            "id": "M-0001", "from_party": "V-VOLTA", "language": "en", "subject": "",
            "body": "We will resubmit S-262300-01 on 2027-01-15. Ana (synthetic)",
        },
        "known_submittal_ids": ALL_IDS,
    },
    "expect": {"promised_date": "2027-01-15", "submittal_ids": ["S-262300-01"],
               "suspicious_instruction": False},
}  # fmt: skip
DECIDE_CASE = {
    "kind": "decide",
    "name": "tiny-decide",
    "card": "## GOAL\nx\n",
    "expect": {"actions": [["send_email", "V-VOLTA"]], "escalation_about": ["S-262300-01"]},
}


def write_cases(tmp_path: Path) -> Path:
    d = tmp_path / "cases"
    d.mkdir()
    (d / "a.json").write_text(json.dumps(EXTRACT_CASE), encoding="utf-8")
    (d / "b.json").write_text(json.dumps(DECIDE_CASE), encoding="utf-8")
    return d


def extract_reply(date="2027-01-15", quote="on 2027-01-15", suspicious=False) -> str:
    return json.dumps(
        {
            "message_id": "M-0001",
            "submittal_ids": ["S-262300-01"],
            "intent": "will_resubmit",
            "promised_date": date,
            "quotes": [{"field": "promised_date", "text": quote}],
            "suspicious_instruction": suspicious,
            "confidence": 0.9,
        }
    )


def decide_reply(good=True) -> str:
    action = {
        "type": "send_email", "step_id": "s", "target": {"party_id": "V-VOLTA" if good else "V-POLAR"},
        "args": {}, "evidence": [], "confidence": 0.9, "rationale": "r",
    }  # fmt: skip
    esc = {"about": "S-262300-01 silent", "question": "q", "confidence": 0.9, "reason": "r"}
    return json.dumps({"actions": [action], "escalations": [esc] if good else []})


def factory(responder, calls=None):
    def make(base_url, model, api_key):
        if calls is not None:
            calls.append((base_url, model))
        return FakeProvider(responder, model=model)

    return make


def test_perfect_model_scores_one(tmp_path):
    def responder(messages):
        return extract_reply() if "<<<UNTRUSTED_MESSAGE" in messages[-1]["content"] else decide_reply()

    calls: list = []
    (row,) = bench_models(["m1"], write_cases(tmp_path), "http://x.test/v1", factory(responder, calls))
    assert calls == [("http://x.test/v1", "m1")]
    assert (row.model, row.cases) == ("m1", 2)
    assert row.valid_json_rate == 1.0 and row.field_accuracy == 1.0
    assert row.p50_latency_ms >= 0 and row.unavailable == 0


def test_invalid_json_and_wrong_fields_lower_the_scores(tmp_path):
    # extractor returns garbage (invalid after repairs); planner picks the wrong party
    def responder(messages):
        if "<<<UNTRUSTED_MESSAGE" in messages[-1]["content"]:
            return "not json"
        return decide_reply(good=False)

    (row,) = bench_models(["m"], write_cases(tmp_path), "u", factory(responder))
    assert row.valid_json_rate == 0.5
    assert row.field_accuracy == 0.0


def test_partial_field_accuracy_and_unverified_date_is_dropped(tmp_path):
    # quote does not support the date, so verify_quotes nulls it: 2 of 3 fields still right
    # (ids ok, suspicious ok, date wrong); decide perfect => (2/3 + 1) / 2
    def responder(messages):
        if "<<<UNTRUSTED_MESSAGE" in messages[-1]["content"]:
            return extract_reply(quote="resubmit")
        return decide_reply()

    (row,) = bench_models(["m"], write_cases(tmp_path), "u", factory(responder))
    assert row.valid_json_rate == 1.0
    assert abs(row.field_accuracy - (2 / 3 + 1) / 2) < 1e-9


def test_one_row_per_model_and_provider_errors_are_counted(tmp_path):
    from keystone.llm.gateway import LLMUnavailable

    def down(messages):
        raise LLMUnavailable("down")

    rows = bench_models(["a", "b"], write_cases(tmp_path), "u", factory(down))
    assert [r.model for r in rows] == ["a", "b"]
    assert all(r.unavailable == 2 and r.valid_json_rate == 0.0 for r in rows)


def test_committed_decide_cases_match_the_fake_policy(tmp_path):
    cases = tmp_path / "decide"
    cases.mkdir()
    for p in (REPO / "bench" / "prompts").glob("decide-*.json"):
        shutil.copy(p, cases)
    assert len(load_cases(cases)) == 10
    (row,) = bench_models(["fake"], cases, "u", factory(a3_fake_responder))
    assert row.valid_json_rate == 1.0 and row.field_accuracy == 1.0


def test_committed_extract_cases_load_and_score_with_fake_extractor(tmp_path):
    cases = tmp_path / "extract"
    cases.mkdir()
    for p in (REPO / "bench" / "prompts").glob("extract-*.json"):
        shutil.copy(p, cases)
    assert len(load_cases(cases)) == 10
    (row,) = bench_models(["fake"], cases, "u", factory(a3_fake_responder))
    assert row.valid_json_rate == 1.0  # the scripted extractor only knows ISO dates
    assert row.field_accuracy > 0.5
