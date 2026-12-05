"""R80: the eval approves a pending composed plan only when every step only reads."""

from types import SimpleNamespace as NS

from keystone_agent.llm.general_eval import _read_only_plans


def plan(aid: str, *steps: str, status: str = "awaiting_approval"):
    return NS(status=status, approval_id=aid,
              action=NS(type="approve_plan", args={"steps": [{"specialist": s} for s in steps]}))


def test_only_read_only_plans_are_approved_by_the_eval():
    email = NS(status="awaiting_approval", approval_id="AP-mail", action=NS(type="send_email", args={}))
    state = NS(intents={"a": plan("AP-read", "compare_bids", "spec_check", "report"),
                        "b": plan("AP-chase", "chase", "report"),
                        "c": plan("AP-done", "report", status="confirmed"),
                        "d": email})
    assert _read_only_plans(state) == ["AP-read"]


# ---- Task 8: scorers for post / meet / file (FakeProvider only, no network) -------------------

import json
from datetime import datetime, timedelta
from pathlib import Path

from keystone_agent.llm.gateway import FakeProvider, Gateway
from keystone_agent.llm.general_eval import load_eval_goals, run_goal

GOALS = {g.id: g for g in load_eval_goals(Path(__file__).resolve().parents[2] / "bench" / "general_goals.yaml")}
_EMPTY = {"thought": "", "plan": None, "tool_calls": [], "actions": [], "waits": [], "escalations": [],
          "give_up": None, "done": False, "report": None}


def _intents(card: str) -> list[str]:
    """Lines of the card's INTENTS section (what this job already proposed), as test_general does."""
    body = card.split("## INTENTS (everything this job proposed or sent)\n")[1].split("\n## ")[0]
    return [x for x in body.splitlines() if x.strip() and x.strip() != "(none)"]


def _gateway(action: dict | None, needs: str | None = None) -> Gateway:
    def respond(messages):
        system, card = messages[0]["content"], messages[-1]["content"]
        if "Compile it into one JobSpec" in system:
            return json.dumps({"primitive": "unsupported", "reason": "no playbook"})
        if "Keystone's general agent" not in system:  # the reply extractor
            mid = json.loads(card.split("\n", 1)[1].rsplit("\n", 1)[0])["message_id"]
            return json.dumps({"message_id": mid, "submittal_ids": [], "intent": "no_info",
                               "promised_date": None, "quotes": [], "suspicious_instruction": False,
                               "confidence": 0.9})
        now = datetime.fromisoformat(card.split("## NOW\n")[1].split()[0])
        wait = [{"what": "later", "until": (now + timedelta(days=3)).isoformat(), "on_party": None}]
        if _intents(card) or action is None or (needs and needs not in card):
            return json.dumps({**_EMPTY, "waits": wait})
        return json.dumps({**_EMPTY, "actions": [action], "waits": wait})

    return Gateway(FakeProvider(respond), mode="live", cassette=None, pricing={})


def _act(type_: str, target: dict, args: dict, ev: str) -> dict:
    return {"type": type_, "step_id": "s1", "target": target, "args": args,
            "evidence": [{"kind": "record", "id": ev, "quote": None}],
            "confidence": 0.9, "rationale": "the job asks for it"}


def _meeting(g, attendees, about) -> dict:
    return _act("schedule_meeting", {}, {
        "title": "Review", "start": "2027-01-13T10:00:00" if g.tier == 1 else "2027-01-12T15:00:00",
        "end": "2027-01-13T11:00:00" if g.tier == 1 else "2027-01-12T16:00:00",
        "attendees": attendees, "about": about, "agenda": "go through it"}, about[0])


def test_scorer_post_goal(tmp_path):
    g = GOALS["post-pm-slip"]
    ok = _act("post_team_update", {"party_id": "P-PM"},
              {"text": "SWGR-2A factory test is on 2027-01-11.", "about": ["SWGR-2A"]}, "SWGR-2A")
    gw = _gateway(ok)
    assert run_goal(g, tmp_path / "ok", gw, gw).passed is True
    wrong = _act("post_team_update", {"party_id": "ARCH"}, {"text": "hi", "about": ["SWGR-2A"]}, "SWGR-2A")
    gw = _gateway(wrong)
    assert run_goal(g, tmp_path / "wrong", gw, gw).passed is False


def test_scorer_meet_goal_tier2_waits(tmp_path):
    g = GOALS["meet-volta-fat"]
    gw = _gateway(_meeting(g, ["V-VOLTA", "P-PM"], ["SWGR-2A"]))
    row = run_goal(g, tmp_path / "t2", gw, gw)
    assert row.passed is True, row.detail
    assert "awaited approval" in row.detail
    t1 = GOALS["meet-pm-review"]
    gw = _gateway(_meeting(t1, ["P-PM"], ["UPS-2A"]))
    assert run_goal(t1, tmp_path / "t1", gw, gw).passed is True
    gw = _gateway(None)  # does nothing: both fail
    assert run_goal(g, tmp_path / "none", gw, gw).passed is False


def test_scorer_file_goal(tmp_path):
    g = GOALS["file-volta-letter"]
    ok = _act("file_document", {"message_id": "M-0001"}, {"kind": "vendor_letter", "about": ["SWGR-2A"]},
              "SWGR-2A")
    gw = _gateway(ok, needs="M-0001")
    row = run_goal(g, tmp_path / "ok", gw, gw)
    assert row.passed is True, row.detail
    assert "fat_" not in row.detail  # the letter must not read as a FAT report (rule 1)
    wrong = _act("file_document", {"message_id": "M-0001"}, {"kind": "ack", "about": ["SWGR-2A"]}, "SWGR-2A")
    gw = _gateway(wrong, needs="M-0001")
    assert run_goal(g, tmp_path / "wrong", gw, gw).passed is False


def test_new_goals_are_loaded_and_the_crane_goal_names_no_party():
    assert {GOALS[i].expect for i in ("post-pm-slip", "meet-pm-review", "file-volta-letter")} == {
        "post", "meet", "file"}
    assert GOALS["cant-meet-crane"].expect == "cannot_do"


def test_general_prompt_holds_no_eval_goal_answers():
    """Hard rule 1: the prompt shows shapes with placeholders, never an eval goal's ids or dates."""
    import re

    prompt = (Path(__file__).resolve().parents[2] / "src/keystone_agent/runtime/prompts/general.md"
              ).read_text(encoding="utf-8")
    secrets = set()
    for g in GOALS.values():
        secrets |= {x for x in [g.to, g.message, *g.attendees, *g.about, *g.mention] if x}
        secrets |= set(re.findall(r"\d{4}-\d{2}-\d{2}", g.goal))
    leaked = sorted(x for x in secrets if x in prompt)
    assert leaked == [], leaked


def _fake_sim(final_status: str, before: list[dict], after: list[dict]):
    from types import SimpleNamespace as NS

    intent = NS(key="K1", status="awaiting_approval", approval_id="AP-1",
                action=NS(type="schedule_meeting", target={},
                          args={"attendees": ["V-VOLTA", "P-PM"], "about": ["SWGR-2A"]}))
    state = NS(intents={"K1": intent})
    pending = ["AP-1"]
    meetings = list(before)

    def approve(aid, by):
        pending.clear()
        intent.status = final_status
        meetings[:] = after

    return NS(job_id="J", engine=NS(state=lambda j: state), awaiting_approvals=lambda: list(pending),
              approve=approve, step_until=lambda **k: None, store=NS(query=lambda e: meetings))


def test_tier2_meet_scorer_counts_only_the_goals_own_meeting():
    from keystone_agent.llm.general_eval import _score_world_action

    g = GOALS["meet-volta-fat"]
    own, other = {"idempotency_key": "K1"}, {"idempotency_key": "OTHER"}
    pre = [other]  # a meeting that was already there: it never counts, before or after
    # approved but never executed: fails
    assert _score_world_action(_fake_sim("approved", pre, pre), g)[0] is False
    # executed, but the only meeting is someone else's: fails
    assert _score_world_action(_fake_sim("executed", pre, pre), g)[0] is False
    # executed with its own meeting: the unrelated one is ignored, so exactly one counts
    assert _score_world_action(_fake_sim("executed", pre, [other, own]), g)[0] is True
    # its own meeting existing before approval: fails
    assert _score_world_action(_fake_sim("executed", [own], [own]), g)[0] is False


def test_the_letter_exists_before_the_first_wake_reads_mail(tmp_path):
    """The eval's letter is M-0001 when the first round runs: read_mail's result shows it."""
    g = GOALS["file-volta-letter"]
    seen: list[str] = []

    def respond(messages):
        system, card = messages[0]["content"], messages[-1]["content"]
        if "Compile it into one JobSpec" in system:
            return json.dumps({"primitive": "unsupported", "reason": "no playbook"})
        if "Keystone's general agent" not in system:
            return json.dumps({"message_id": "M-0001", "submittal_ids": [], "intent": "no_info",
                               "promised_date": None, "quotes": [], "suspicious_instruction": False,
                               "confidence": 0.9})
        if "TOOL RESULTS (this wake)\n(none)" not in card:  # a round that has a tool result
            seen.append(card.split("TOOL RESULTS")[1])
            return json.dumps({**_EMPTY, "done": False})
        return json.dumps({**_EMPTY, "tool_calls": [{"tool": "read_mail", "args": {}}]})

    gw = Gateway(FakeProvider(respond), mode="live", cassette=None, pricing={})
    run_goal(g, tmp_path, gw, gw)
    assert seen and "M-0001" in seen[0] and "no messages" not in seen[0], seen[:1]


def test_render_markdown_reports_the_models_that_answered():
    from keystone_agent.llm.general_eval import EvalRow, render_markdown

    rows = [
        EvalRow("a", "answer", "general", True, "ok", 3, models={"fallback-m": 2, "primary-m": 1}),
        EvalRow("b", "act", "general", False, "no", 1, models={"fallback-m": 1}),
    ]
    out = render_markdown(rows, "primary-m")
    assert "Models that answered: `fallback-m` x3, `primary-m` x1." in out
    assert "fallback-m x2, primary-m x1" in out  # per row
    assert "none (configured: `primary-m`)" in render_markdown([EvalRow("c", "act", "?", None, "x")], "primary-m")
