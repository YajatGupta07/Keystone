"""keystone ui: the web app's API. Recordings and the scripted policy only: no network, no key."""

import time

import pytest
from starlette.testclient import TestClient

from keystone_agent.cli import _fake_config
from keystone_agent.config import load_config
from keystone_agent.harness.simulation import REPO_ROOT
from keystone_agent.host import build_gateways
from keystone_agent.ui import MAX_BODY, UiApp, build_app

RECORDED = ["A3", "C2-procure-disagreement", "C2-procure-switchgear", "G-po-ack"]


class Page:
    """What the page does: post an action, then poll until the worker is idle."""

    def __init__(self, config, workdir) -> None:
        self.ui = UiApp(config, workdir, REPO_ROOT, approver="tester")
        self.http = TestClient(build_app(self.ui), base_url="http://127.0.0.1")

    def get(self, path, **params):
        r = self.http.get(f"/api/{path}", params=params)
        assert r.status_code == 200, r.text
        return r.json()

    def post(self, path, **body):
        r = self.http.post(f"/api/{path}", json=body)
        assert r.status_code == 200, r.text
        while (s := self.get("state"))["busy"]:
            time.sleep(0.02)
        return s

    def refused(self, path, **body) -> dict:
        r = self.http.post(f"/api/{path}", json=body)
        assert r.status_code == 400, r.text
        return r.json()["error"]

    def decide(self, s, approve=True, **extra):
        a = s["run"]["approvals"][0]
        return self.post("decide", approval_id=a["approval_id"], digest=a["digest"], approve=approve, **extra)

    def finish(self, s):
        for _ in range(60):
            assert s["error"] is None, s["error"]
            if s["run"]["approvals"]:
                s = self.decide(s)
            elif s["run"]["can_continue"]:
                s = self.post("advance")
            else:
                return s
        raise AssertionError("the job never stopped")


@pytest.fixture
def make(tmp_path, monkeypatch):
    for key in ("GROQ_API_KEY", "GROQ_API_KEYS", "GEMINI_API_KEY", "GEMINI_API_KEYS"):
        monkeypatch.delenv(key, raising=False)
    open_pages = []

    def build(fake=False):
        page = Page(_fake_config(None, "live") if fake else load_config(None, "groq"), tmp_path / "ui")
        open_pages.append(page)
        return page

    yield build
    for page in open_pages:
        page.ui.close()


def test_setup_lists_what_is_on_disk(make):
    setup = make().get("setup")
    assert len(setup["examples"]) == len(list((REPO_ROOT / "scenarios").glob("*.yaml"))) > 0
    assert [x["id"] for x in setup["examples"] if x["recorded"]] == RECORDED
    assert setup["live_ready"] is False and setup["missing_keys"] == ["GROQ_API_KEY"]
    assert setup["models"]["planner"] == load_config(None, "groq").llm.planner.model


@pytest.mark.parametrize("example", RECORDED)
def test_recorded_job_runs_to_its_report_through_the_page(make, example):
    page = make()
    s = page.finish(page.post("start", example=example, mode="replay"))
    run = s["run"]
    assert run["status"] == "done" and run["report"]["lines"]
    items = {i["id"]: i["status"] for i in page.get("records").get("item", [])}
    for step in run["plan"]:  # asked is not confirmed: an item's step is done only when its record says so
        status = items.get(step["id"].removeprefix("item-"), "confirmed")
        assert (step["state"] == "done") == (status == "confirmed"), step
    assert run["counts"]["sent"] == run["counts"]["human"] > 0  # nothing left without a yes
    assert run["usage"]["calls"] > 0 and run["cards"]
    ref = next(c["ref"] for c in run["cards"] if c["ref"])
    assert page.get("explain", ref=ref)
    assert {"party", "message"} <= page.get("records").keys()
    assert page.get("ledger")[0]["kind"] == "job_created"


def test_nothing_is_sent_before_a_yes_and_a_no_needs_a_reason(make):
    page = make()
    s = page.post("start", example="A3", mode="replay")
    first = s["run"]["approvals"][0]
    assert s["run"]["counts"]["sent"] == 0 and first["body"] and first["to"]["email"]
    assert "Decide" in page.refused("advance")["message"]
    assert "why" in page.refused("decide", approval_id=first["approval_id"], approve=False)["message"]
    s = page.decide(s, approve=False, note="wrong person")
    assert s["run"]["counts"]["sent"] == 0
    assert first["approval_id"] not in [a["approval_id"] for a in s["run"]["approvals"]]


def test_a_yes_for_other_text_is_refused(make):
    page = make()
    s = page.post("start", example="A3", mode="replay")
    aid = s["run"]["approvals"][0]["approval_id"]
    assert "which text" in page.refused("decide", approval_id=aid, approve=True)["message"]
    s = page.post("decide", approval_id=aid, digest="0" * 64, approve=True)
    assert s["error"] and s["run"]["counts"]["sent"] == 0


def test_crash_then_finish_sends_everything_once(make):
    page = make()
    s = page.decide(page.post("start", example="G-po-ack", mode="replay"))
    s = page.finish(page.post("crash"))
    assert s["run"]["restarts"] == 1 and s["run"]["status"] == "done" and s["run"]["counts"]["sent"] == 7


def test_a_run_that_leaves_its_recording_stops(make):
    page = make()
    page.post("start", example="A3", mode="replay")
    s = page.post("crash")  # the planner is asked something the recording never was
    assert s["error"]["code"] == "not_recorded" and not s["run"]["can_continue"]
    s = page.finish(page.post("start", example="A3", mode="replay", force=True))
    assert s["run"]["status"] == "done"


def test_a_run_that_left_its_recording_carries_on_live(make, monkeypatch):
    page = make()
    assert page.refused("go-live")["message"] == "Start a job first."
    page.post("start", example="A3", mode="replay")
    assert page.refused("go-live")["message"].startswith("Only a recording that ran out")
    s = page.post("crash")
    assert s["run"]["off_recording"] and s["run"]["mode"] == "replay"
    assert page.refused("go-live")["code"] == "no_key"  # nothing changed: the run waits for a key
    monkeypatch.setenv("GROQ_API_KEY", "test-only")  # the scripted policy answers; no network
    fake = _fake_config(None, "live")
    monkeypatch.setattr(page.ui.host, "_gateways",
                        lambda sc: build_gateways(fake, sc.id, "live", REPO_ROOT))
    s = page.post("go-live")
    assert s["error"] is None and s["run"]["mode"] == "live" and not s["run"]["off_recording"]
    assert s["run"]["restarts"] == 2
    s = page.finish(s)
    assert s["run"]["status"] == "done"
    assert all(not c["problems"] for c in page.get("receipt")["checks"])  # still sent once each


def test_own_project_and_own_job(make):
    page = make(fake=True)
    csv = (REPO_ROOT / "examples" / "project.csv").read_text(encoding="utf-8")
    bad = page.refused("project", filename="x.csv", text=csv.replace("dana.whitfield@example.test", "nope"))
    assert "'nope' does not look like an address" in bad["message"]
    r = page.http.post("/api/project", json={"filename": "../../my plant.csv", "text": csv}).json()
    assert r["id"] == "my-plant" and (page.ui.workdir / "projects" / "my-plant.json").is_file()
    goal = "Chase <b>every</b> late submittal."
    s = page.post("start", goal=goal, project="my-plant", start="2027-03-01", days=10, mode="live")
    assert s["run"]["goal"] == goal and s["run"]["start"].startswith("2027-03-01")
    assert "<b>every</b>" not in "".join(c["html"] for c in s["run"]["cards"])
    assert {p["id"] for p in page.get("records")["party"]} == {"OWNER", "V-NORTHWIND", "KEYSTONE"}


def test_closed_app_carries_on_with_the_same_job(make):
    page = make()
    s = page.decide(page.post("start", example="G-po-ack", mode="replay"))
    page.ui.close()
    page.ui.close = lambda: None
    again = make()
    assert again.get("state")["run"] is None
    assert again.get("setup")["resumable"]["id"] == "G-po-ack"
    s = again.finish(again.post("resume"))
    assert s["run"]["status"] == "done" and s["run"]["counts"]["sent"] == 7
    again.ui.close()
    again.ui.close = lambda: None
    assert make().get("setup")["resumable"] is None  # a finished job is not "still open"


def test_inject_reaches_the_world(make):
    page = make(fake=True)
    page.post("start", example="A3", mode="live")
    vendor = next(p["id"] for p in page.get("records")["party"] if p["role"] == "vendor")
    s = page.post("inject", kind="vendor_reply", party_id=vendor, body="We ship on 2027-02-03.")
    assert s["error"] is None and s["run"]["counts"]["replies"] == 1
    assert any("We ship on 2027-02-03." in m["body"] for m in page.get("records")["message"])
    assert page.post("inject", kind="vendor_reply", party_id="V-NOBODY", body="hi")["error"]


@pytest.mark.parametrize("body, words", [
    ({"goal": " "}, "Write what"),
    ({"goal": "x", "mode": "replay"}, "live model"),
    ({"goal": "x", "project": "../secret"}, "not here"),
    ({"goal": "x", "days": "many"}, "real start date"),
    ({"goal": "x", "days": 0}, "between 1 and 365"),
    ({"example": "../x"}, "not in the scenarios"),
    ({"example": "H1-fat-cascade", "mode": "replay"}, "no recording"),
    ({"example": "A3", "mode": "replay", "goal": "other words"}, "own wording"),
])
def test_bad_starts_say_what_to_do(make, body, words):
    assert words in make(fake=body.get("mode") != "replay").refused("start", **body)["message"]


def test_live_without_a_key_names_the_variable(make):
    assert "GROQ_API_KEY" in make().refused("start", goal="x")["message"]


def test_only_this_page_can_act(make):
    http = make().http
    assert http.get("/api/state", headers={"host": "evil.example"}).status_code == 400
    for kw in ({"json": {}, "headers": {"origin": "http://evil.example"}},
               {"content": "{}", "headers": {"content-type": "text/plain"}},
               {"content": "[]", "headers": {"content-type": "application/json"}},
               {"content": b"x" * (MAX_BODY + 1), "headers": {"content-type": "application/json"}}):
        assert http.post("/api/start", **kw).status_code == 400
    page = http.get("/")
    assert page.status_code == 200 and "frame-ancestors 'none'" in page.headers["content-security-policy"]


def test_page_has_no_job_written_into_it(make):
    """The page must draw what the API says: no example goal, vendor or record id in its files."""
    page = make()
    web = REPO_ROOT / "src" / "keystone_agent" / "web"
    text = "".join((web / f).read_text(encoding="utf-8") for f in ("index.html", "app.js"))
    assert not [x["id"] for x in page.get("setup")["examples"] if x["goal"] in text or f'"{x["id"]}"' in text]
    page.post("start", example="A3", mode="replay")
    rows = page.get("records")
    assert not [r["id"] for k in ("party", "submittal", "po", "equipment") for r in rows[k] if r["id"] in text.split()]
    assert "http://" not in text.replace("http://www.w3.org/2000/svg", "") and "https://" not in text


def test_a_question_is_answered_once_and_kept(make):
    page = make(fake=True)
    s = page.post("start", example="C-crane-wind")  # refused at once: it asks a person
    (q,) = s["run"]["questions"]
    assert q["ref"].startswith("E-") and q["answer"] is None and not q["acts"]
    assert "Write or pick" in page.refused("answer", ref=q["ref"], answer=" ")["message"]
    s = page.post("answer", ref=q["ref"], answer="ask the lift supervisor")
    (q,) = s["run"]["questions"]
    assert (q["answer"]["answer"], q["answer"]["by"]) == ("ask the lift supervisor", "tester")
    assert s["run"]["status"] == "blocked_on_human"  # an answer never lifts a refusal
    assert "already answered" in page.post("answer", ref=q["ref"], answer="again")["error"]["message"]


def test_proof_rechecks_the_running_job(make):
    page = make()
    page.post("start", example="A3", mode="replay")
    r = page.get("receipt")
    assert r["ok"] and len(r["seal"]["sha256"]) == 64 and r["did"]["approvals"] == 0


def test_shared_online_needs_the_password(make):
    ui = make().ui
    http = TestClient(build_app(ui, hosts=["keystone.example.test"], password="pass-word-1"),
                      base_url="https://keystone.example.test")
    r = http.get("/api/setup")
    assert r.status_code == 401 and r.headers["www-authenticate"].startswith("Basic")
    assert http.get("/api/setup", auth=("friend", "wrong-pass")).status_code == 401
    assert http.get("/api/setup", auth=("friend", "pass-word-1")).status_code == 200
    other = TestClient(build_app(ui, hosts=["keystone.example.test"], password="pass-word-1"),
                       base_url="https://evil.example.test")
    assert other.get("/api/setup", auth=("friend", "pass-word-1")).status_code == 400  # other address
