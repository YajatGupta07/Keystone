"""R126: the last day a submittal can move without delaying the project, beside each decision."""

from datetime import date, timedelta

import pytest

from keystone_agent.runtime.lastsafe import last_safe
from keystone_agent.specialists.cpm import compute, submittal_schedule_risk
from keystone_agent.world.models import Activity, Submittal
from tests.mcp.test_servers import call, host  # noqa: F401
from tests.mcp.test_tasks import client, poll, start
from tests.test_ui import make  # noqa: F401

DAY0 = date(2027, 1, 11)
ACTS = [{"id": "A-1", "name": "Pour", "duration_days": 30, "predecessors": []},
        {"id": "A-2", "name": "Set gear", "duration_days": 5, "predecessors": ["A-1"]}]
SUB = {"id": "S-1", "spec_section": "26 13 00", "equipment_id": "E", "vendor_id": "V", "status": "pending",
       "due": "2027-01-04", "review_days": 10, "fab_lead_days": 15, "needed_for": "A-2"}


class Store:
    def __init__(self, *subs, acts=ACTS):
        self.rows = {"submittal": list(subs), "activity": acts}

    def query(self, entity):
        return self.rows[entity]


def one(today=DAY0, acts=ACTS, **patch):
    return last_safe(Store({**SUB, **patch}, acts=acts), DAY0, today)


def test_it_is_the_last_vendor_date_the_schedule_check_accepts():
    got = one()["S-1"]
    assert (got["date"], got["days_left"]) == ("2027-01-16", 5)  # day 30 - 15 - 10
    sub, cpm = Submittal.model_validate(SUB), compute([Activity.model_validate(a) for a in ACTS])
    risk = lambda d: submittal_schedule_risk([sub], cpm, DAY0, {"S-1": d})[0].at_risk
    last = date.fromisoformat(got["date"])
    assert risk(last) is False and risk(last + timedelta(days=1)) is True


@pytest.mark.parametrize("patch,today,says", [
    ({}, DAY0, "S-1: the vendor must send it by 16 Jan 2027 (5 days left). Later than that, the project finishes late."),
    ({}, date(2027, 1, 15), "(1 day left)"),
    ({}, date(2027, 1, 16), "(today)"),
    ({}, date(2027, 1, 18), "S-1: the vendor had to send it by 16 Jan 2027, 2 days ago. The project finishes late unless time is made up."),
    ({"promised_date": "2027-01-20", "promised_firm": True}, DAY0, "The vendor promised 20 Jan 2027: 4 days too late."),
    ({"promised_date": "2027-01-20", "promised_firm": False}, DAY0, "The vendor's tentative date is 20 Jan 2027: 4 days too late."),
    ({"promised_date": "2027-01-14", "promised_firm": True}, DAY0, "The vendor promised 14 Jan 2027: 2 days to spare."),
    ({"promised_date": "2027-01-16", "promised_firm": True}, DAY0, "The vendor promised 16 Jan 2027: no days to spare."),
    # the vendor has sent it: the clock is now the reviewer's
    ({"status": "submitted", "promised_date": "2027-01-20"}, DAY0, "S-1: the review must be back by 26 Jan 2027 (15 days left)."),
])
def test_it_says_so_in_plain_words(patch, today, says):
    text = one(today, **patch)["S-1"]["text"]
    assert says in text
    assert "promised" not in text or patch.get("status") != "submitted"


@pytest.mark.parametrize("patch", [{"status": "approved"}, {"status": "approved_as_noted"}, {"needed_for": ""}, {"needed_for": "A-9"}])
def test_nothing_is_shown_without_a_schedule_or_once_approved(patch):
    assert one(**patch) == {}


def test_a_broken_schedule_hides_the_line_not_the_approval():
    assert one(acts=[{**ACTS[0], "predecessors": ["A-2"]}, ACTS[1]]) == {}
    assert one(acts=[]) == {}


@pytest.mark.parametrize("bad", [{"fab_lead_days": 20_000_000}, {"due": "soon"}])
def test_one_odd_row_hides_only_its_own_line(bad):
    assert list(last_safe(Store({**SUB, "id": "S-0", **bad}, SUB), DAY0, DAY0)) == ["S-1"]


def test_the_page_puts_the_most_urgent_email_first(make):  # noqa: F811
    run = make(fake=True).post("start", example="A3", mode="live")["run"]
    days = [a["last_safe"][0]["date"] for a in run["approvals"]]
    assert len(days) > 1 and days == sorted(days) and days[0] == "2027-01-11"
    assert "S-262300-01: the vendor must send it by 11 Jan 2027 (today)" in run["approvals"][0]["last_safe"][0]["text"]


def test_a_recording_shows_the_days_but_keeps_its_order(make):  # noqa: F811
    page = make()
    s = page.post("start", example="A3", mode="replay")
    assert sorted(x["date"] for a in s["run"]["approvals"] for x in a["last_safe"]) == [
        "2027-01-11", "2027-01-12", "2027-01-13", "2027-01-21", "2027-01-30"]
    assert page.finish(s)["run"]["status"] == "done"  # in another order it leaves the recording


def test_a_question_carries_it_too(make):  # noqa: F811
    page = make()
    questions = page.finish(page.post("start", example="A3", mode="replay"))["run"]["questions"]
    assert any(q["last_safe"] for q in questions)


def test_a_job_without_submittals_shows_nothing(make):  # noqa: F811
    run = make().post("start", example="G-po-ack", mode="replay")["run"]
    assert run["approvals"] and all(a["last_safe"] == [] for a in run["approvals"])


@pytest.mark.anyio
async def test_another_agent_gets_it_in_the_list_and_in_the_form(host):  # noqa: F811
    async with client(host) as c:
        tid = (await start(c))["taskId"]
        task = await poll(c, tid, "input_required")
        listed = (await call(c, "list_approvals"))["approvals"]
        said = [x["text"] for a in listed for x in a["last_safe"]]
        forms = "\n".join(f["params"]["message"] for f in task["inputRequests"].values())
        assert said and all(t in forms for t in said)
