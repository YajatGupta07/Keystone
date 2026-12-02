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
