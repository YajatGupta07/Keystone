"""keystone ui: the live demo server. Replay cassettes only, no network, no key."""

import http.client
import json
import threading
from pathlib import Path

import pytest

from keystone_agent.config import load_config
from keystone_agent.harness.simulation import REPO_ROOT
from keystone_agent.host import Host
from keystone_agent.story import load_run
from keystone_agent.ui import UiApp, make_server

MAIN = ["A3", "G-po-ack", "C2-procure-switchgear", "C2-procure-disagreement"]


class Client:
    def __init__(self, port: int) -> None:
        self.port = port

    def call(self, method, path, body=None, headers=None, raw=None):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=60)
        hdrs = {"Content-Type": "application/json", **(headers or {})}
        data = raw if raw is not None else (json.dumps(body or {}).encode() if method == "POST" else None)
        conn.request(method, path, data, hdrs)
        r = conn.getresponse()
        payload = r.read()
        conn.close()
        ctype = r.getheader("Content-Type") or ""
        return r.status, (json.loads(payload) if "json" in ctype else payload.decode())

    def post(self, path, body=None, **kw):
        return self.call("POST", path, body, **kw)

    def get(self, path):
        return self.call("GET", path)


@pytest.fixture
def ui(tmp_path):
    host = Host(load_config(None, "groq"), tmp_path, "replay", repo_root=REPO_ROOT)
    app = UiApp(host)
    server = make_server(app, 0)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    client = Client(server.server_address[1])
    client.server, client.run_dir, client.app = server, tmp_path, app
    yield client
    server.shutdown()
    server.server_close()
    app.close()


def start(c: Client, scenario: str) -> dict:
    code, s = c.post("/api/load", {"scenario": scenario})
    assert code == 200 and not s["started"]
    code, s = c.post("/api/start", {"goal": s["goal"]})
    assert code == 200, s
    return s


def finish(c: Client, s: dict, use_next: bool) -> dict:
    for _ in range(200):
        if s["approvals"]:
            code, s = c.post("/api/approve", {"approval_id": s["approvals"][0]["id"]})
        elif s["finished"]:
            return s
        elif s["can_step"]:
            code, s = c.post("/api/step" if use_next else "/api/run")
        else:
            pytest.fail(f"stuck: {s.get('stopped')}")
        assert code == 200, s
    pytest.fail("did not finish")


@pytest.mark.parametrize("scenario", MAIN)
def test_main_scenarios_finish_with_presenter_approvals(ui, scenario):
    s = finish(ui, start(ui, scenario), use_next=False)
    assert s["finished"] and s["report_html"]
    assert "Final report" not in "".join(s["cards"])  # the report shows once, in its own panel
    by = [e["payload"]["by"] for e in load_run(ui.run_dir / scenario)["events"]
          if e["kind"] == "approval_granted"]
    assert by and set(by) == {"presenter"}
    page = "".join(s["cards"])
    assert "approved by you" in page
    for jargon in ("specialist_call", "policy_eval", "Tier 2", "find_vendors", "min_ka pass"):
        assert jargon not in page


def test_next_step_only_path_and_new_cards(ui):
    s = start(ui, "C2-procure-switchgear")
    seen = len(s["cards"])
    s = finish(ui, s, use_next=True)
    assert len(s["cards"]) > seen and s["finished"]


def test_next_step_refused_while_approval_open(ui):
    s = start(ui, "C2-procure-switchgear")
    while not s["approvals"]:
        s = ui.post("/api/run")[1]
    code, err = ui.post("/api/step")
    assert code == 400 and "approval" in err["error"].lower()
    assert "Place a purchase order with Volta" in s["approvals"][0]["html"]
    assert "$155,500.00" in s["approvals"][0]["html"]


def test_crash_refused_while_approval_open(ui):
    s = start(ui, "C2-procure-switchgear")
    while not s["approvals"]:
        s = ui.post("/api/run")[1]
    code, err = ui.post("/api/crash")
    assert code == 400 and "approval" in err["error"].lower()
    assert ui.post("/api/approve", {"approval_id": s["approvals"][0]["id"]})[0] == 200  # still healthy


@pytest.mark.parametrize("scenario", MAIN)
def test_crash_after_approvals_still_finishes(ui, scenario):
    s = start(ui, scenario)
    while not s["approvals"]:
        s = ui.post("/api/run")[1]
    s = ui.post("/api/approve", {"approval_id": s["approvals"][0]["id"]})[1]
    while s["approvals"]:  # decide every open request first
        s = ui.post("/api/approve", {"approval_id": s["approvals"][0]["id"]})[1]
    code, s = ui.post("/api/crash")
    assert code == 200, s
    assert 'class="band restart' in "".join(s["cards"]) and s["restarts"] == 1
    assert finish(ui, s, use_next=False)["finished"]


def test_reject_needs_note_and_never_a_traceback(ui):
    s = start(ui, "C2-procure-switchgear")
    while not s["approvals"]:
        s = ui.post("/api/run")[1]
    aid = s["approvals"][0]["id"]
    code, err = ui.post("/api/reject", {"approval_id": aid})
    assert code == 400 and "why" in err["error"]
    code, out = ui.post("/api/reject", {"approval_id": aid, "note": "too dear"})
    assert code == 200 and "Traceback" not in json.dumps(out)
    page = "".join(out["cards"])
    assert "rejected by you: too dear" in page and "Emailed" not in page
    assert out["notice"] or out["can_step"]
    by = [e["payload"].get("by") for e in load_run(ui.run_dir / "C2-procure-switchgear")["events"]
          if e["kind"] == "approval_denied"]
    assert by == ["presenter"]


def test_edited_goal_in_replay_is_a_friendly_error(ui):
    ui.post("/api/load", {"scenario": "A3"})
    code, err = ui.post("/api/start", {"goal": "Order <b>pizza</b> for the site"})
    assert code == 400 and "not recorded" in err["error"] and "--mode live" in err["error"]


def test_scenarios_list_main_four_first_with_plain_titles(ui):
    code, j = ui.get("/api/scenarios")
    assert code == 200 and j["mode"] == "replay"
    titles = [x["title"] for x in j["scenarios"] if x["main"]]
    assert titles[0] == "Chase late submittals" and "Buy the 480 V switchgear" in titles
    assert not any(x["available"] for x in j["scenarios"] if not x["main"])


@pytest.mark.parametrize(
    ("path", "body", "kw"),
    [
        ("/api/load", {"scenario": "nope"}, {}),
        ("/api/start", {"goal": "x"}, {}),  # nothing loaded
        ("/api/step", {}, {}),
        ("/api/approve", {"approval_id": "AP-x"}, {}),
        ("/api/load", None, {"raw": b"{not json"}),
        ("/api/load", None, {"raw": b"[1]"}),
        ("/api/load", None, {"raw": b"x" * 100, "headers": {"Content-Length": "70000"}}),
        ("/api/load", {"scenario": "A3"}, {"headers": {"Content-Type": "text/plain"}}),
        ("/api/load", {"scenario": "A3"}, {"headers": {"Host": "evil.example"}}),
    ],
)
def test_errors_are_400_json(ui, path, body, kw):
    code, out = ui.post(path, body, **kw)
    assert code == 400 and isinstance(out["error"], str) and "Traceback" not in out["error"]


def test_state_before_load_and_unknown_route(ui):
    assert ui.get("/api/state")[1]["loaded"] is False
    assert ui.get("/nope")[0] == 404


def test_bound_to_loopback_and_page_has_no_external_urls(ui):
    assert ui.server.server_address[0] == "127.0.0.1"
    code, page = ui.get("/")
    assert code == 200 and "Run until I'm needed" in page
    assert "http://" not in page and "https://" not in page and "<script src" not in page
    for label in ("Start", "Next step", "Approve", "Reject", "Simulate a crash", "Start again"):
        assert label in page


def test_host_step_moves_one_instant(tmp_path):
    host = Host(load_config(None, "groq"), tmp_path, "replay", repo_root=Path(REPO_ROOT))
    host.load_scenario("C2-procure-switchgear")
    host.start_job()
    host.sim.step_until(None, until_quiet=True)
    host.approve(host.approvals()[0]["approval_id"], by="presenter")
    first = host.sim.clock.next_at()
    assert first is not None
    assert host.step()["sim_time"] == first.isoformat()
    host.close()


def test_waiting_email_is_not_called_emailed(ui):
    s = start(ui, "C2-procure-switchgear")
    while not s["approvals"]:
        s = ui.post("/api/run")[1]
    page = "".join(s["cards"])
    assert "Wants to place a purchase order with Volta Switchgear Co." in page
    assert "waiting for your approval" in page and "Emailed" not in page and "Sent the purchase order" not in page


def test_plain_english_cards(ui):
    s = finish(ui, start(ui, "C2-procure-switchgear"), use_next=False)
    page = "".join(s["cards"])
    for text in ("Find vendors who can supply the package", "Check each quote against the spec",
                 "Short-circuit rating: needs at least 65 kA, quote says 65 kA",
                 "Voltage: needs 480 V, quote says 480 V", "Delivery: needs within 20 weeks, quote says 16 weeks",
                 "Checked Volta Switchgear Co.&#x27;s quote against the spec: all 3 pass",
                 "Picked Volta Switchgear Co.: the cheapest bid that meets",
                 "Recorded Volta Switchgear Co.&#x27;s ship date: 19 Apr 2027",
                 "Agent woke up: starting the job", "Sent the purchase order to Volta Switchgear Co.",
                 "Answer found: ships on 19 Apr 2027 (quote checked word for word)", "this is the 1st"):
        assert text in page, text
    assert "find_vendors on package" not in page and "min_ka pass" not in page


def test_failed_load_leaves_no_half_state(ui, monkeypatch):
    def boom(*_a, **_k):
        raise ValueError("disk full")
    monkeypatch.setattr(ui.app.host, "load_scenario", boom)
    assert ui.post("/api/load", {"scenario": "A3"})[0] == 400
    assert ui.get("/api/state")[1]["loaded"] is False
    assert ui.post("/api/start", {"goal": "x"})[0] == 400


def test_slow_call_times_out_politely_and_state_still_answers(ui, monkeypatch):
    import threading

    ui.app.timeout = 0.3
    release, finished = threading.Event(), threading.Event()

    def hung(*_a, **_k):
        release.wait(10)
        finished.set()

    monkeypatch.setattr(ui.app.host, "load_scenario", hung)
    code, err = ui.post("/api/load", {"scenario": "A3"})
    assert code == 400 and "too long" in err["error"]
    try:
        assert ui.get("/api/state")[0] == 200
        assert not finished.is_set()  # answered while the hung call was still running, not queued behind it
    finally:
        release.set()
        assert finished.wait(5)


def test_plan_approval_panel_shows_the_plan(ui):
    s = start(ui, "C2-procure-switchgear")
    while not s["approvals"]:
        s = ui.post("/api/run")[1]

    def render() -> str:
        view = {**ui.app.host.approvals()[0], "type": "approve_plan",
                "plan": "1. Ask <b>Volta</b> for a date"}
        return ui.app._approval_html(view)

    html = ui.app.call(render)
    assert "Approve this plan" in html and "1. Ask &lt;b&gt;Volta&lt;/b&gt; for a date" in html


def test_oversize_body_refusal_survives_unread_body(ui):
    # Closing with unread request bytes RSTs on Windows and used to eat the 400 (~3% of calls).
    for _ in range(300):
        code, out = ui.post("/api/load", None, raw=b"x" * 100, headers={"Content-Length": "70000"})
        assert code == 400 and "too large" in out["error"]


def test_oversize_body_with_a_wrong_content_type_or_route_still_answers(ui):
    for path, hdrs, msg in (
        ("/api/load", {"Content-Length": "70000", "Content-Type": "text/plain"}, "JSON only"),
        ("/api/nope", {"Content-Length": "70000"}, "Not found"),
    ):
        for _ in range(100):
            code, out = ui.post(path, None, raw=b"x" * 100, headers=hdrs)
            assert code in (400, 404) and msg in out["error"]
