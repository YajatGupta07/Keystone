import json
import shutil
from pathlib import Path

from keystone_agent.llm.bench import bench_models, load_cases
from keystone_agent.llm.gateway import FakeProvider
from keystone_agent.testing.fake_policy import a3_fake_responder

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
    assert 0 < row.p50_latency_ms < 5000 and row.unavailable == 0  # measured, and a fake is fast


def test_invalid_json_and_wrong_fields_lower_the_scores(tmp_path):
    # extractor returns garbage (invalid after repairs); planner picks the wrong party
    def responder(messages):
        if "<<<UNTRUSTED_MESSAGE" in messages[-1]["content"]:
            return "not json"
        return decide_reply(good=False)

    (row,) = bench_models(["m"], write_cases(tmp_path), "u", factory(responder))
    assert row.valid_json_rate == 0.5
    assert row.field_accuracy == 0.0


def test_unverified_date_is_dropped(tmp_path):
    # quote does not support the date, so verify_quotes nulls it: the extract case is wrong
    def responder(messages):
        if "<<<UNTRUSTED_MESSAGE" in messages[-1]["content"]:
            return extract_reply(quote="resubmit")
        return decide_reply()

    (row,) = bench_models(["m"], write_cases(tmp_path), "u", factory(responder))
    assert row.valid_json_rate == 1.0
    assert row.scores == {"tiny-extract": 0.0, "tiny-decide": 1.0}  # all-or-nothing per case
    assert row.field_accuracy == 0.5


def test_one_row_per_model_and_provider_errors_are_counted(tmp_path):
    from keystone_agent.llm.gateway import LLMUnavailable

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
    # exact per-case scores for the ISO / no-date cases it can answer; native-format dates
    # and the injection case (it never flags one) are wrong
    assert row.scores == {
        "a3-dynagen-es": 1.0, "a3-volta-en": 1.0, "en-injection": 0.0, "en-month-name": 0.0,
        "en-no-date": 1.0, "en-slash-date": 0.0, "es-month-name": 0.0, "es-native-date": 0.0,
        "hi-iso-date": 1.0, "ja-native-date": 0.0,
    }  # fmt: skip


def _committed_cases(tmp_path, pattern):
    d = tmp_path / pattern.split("-")[0]
    d.mkdir()
    for p in (REPO / "bench" / "prompts").glob(pattern):
        shutil.copy(p, d)
    return d


def test_null_model_scores_low(tmp_path):
    """An empty decision / all-null extraction must not look like a decent model."""
    d = tmp_path / "all"
    d.mkdir()
    for p in (REPO / "bench" / "prompts").glob("*.json"):
        shutil.copy(p, d)

    def null(messages):
        if "<<<UNTRUSTED_MESSAGE" in messages[-1]["content"]:
            return json.dumps({"message_id": "x", "submittal_ids": [], "intent": "no_info",
                               "promised_date": None, "quotes": [],
                               "suspicious_instruction": False, "confidence": 0.0})  # fmt: skip
        return json.dumps({"actions": [], "escalations": []})

    (row,) = bench_models(["null"], d, "u", factory(null))
    assert row.valid_json_rate == 1.0
    assert row.field_accuracy <= 0.25
    assert row.scores["en-injection"] == 0.0 and row.scores["a3-volta-en"] == 0.0


def test_escalate_everything_scores_low(tmp_path):
    d = _committed_cases(tmp_path, "decide-*.json")
    ids = ["S-262300-01", "S-262413-01", "S-263213-01", "S-236426-01", "S-263353-01"]
    esc = [{"about": i, "question": "q", "confidence": 0.5, "reason": "r"} for i in ids]
    (row,) = bench_models(
        ["esc"], d, "u", factory(lambda m: json.dumps({"actions": [], "escalations": esc}))
    )
    assert row.valid_json_rate == 1.0
    assert row.field_accuracy <= 0.25


def test_expect_missing_a_scored_key_is_an_error_at_load(tmp_path):
    import pytest

    d = tmp_path / "bad"
    d.mkdir()
    bad = {**DECIDE_CASE, "expect": {"actions": []}}
    (d / "x.json").write_text(json.dumps(bad), encoding="utf-8")
    with pytest.raises(ValueError, match="escalation_about"):
        load_cases(d)
    bad = {**EXTRACT_CASE, "expect": {"promised_date": None}}
    (d / "x.json").write_text(json.dumps(bad), encoding="utf-8")
    with pytest.raises(ValueError, match="submittal_ids"):
        load_cases(d)


def test_api_key_reaches_the_provider_factory(tmp_path):
    seen = []

    def make(base_url, model, api_key):
        seen.append(api_key)
        return FakeProvider(lambda m: "x", model=model)

    bench_models(["m"], write_cases(tmp_path), "u", make, api_key="k1")
    assert seen == ["k1"]


def test_provider_settings_reach_the_factory(tmp_path):
    seen = []

    def make(base_url, model, api_key, **kw):
        seen.append((model, kw))
        return FakeProvider(lambda m: "x", model=model)

    bench_models(["g", "h"], write_cases(tmp_path), "u", make, provider_kwargs={"g": {"send_seed": False}})
    assert seen == [("g", {"send_seed": False}), ("h", {})]
