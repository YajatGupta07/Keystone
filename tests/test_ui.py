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
    client.server, client.run_dir = server, tmp_path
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
    assert s["finished"] and s["report_html"] and "Final report" in "".join(s["cards"])
    by = [e["payload"]["by"] for e in load_run(ui.run_dir / scenario)["events"]
          if e["kind"] == "approval_granted"]
    assert by and set(by) == {"presenter"}
    page = "".join(s["cards"])
    assert "approved by you" in page
    for jargon in ("specialist_call", "policy_eval", "Tier 2"):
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


def test_crash_while_waiting_shows_restart_and_finishes(ui):
    s = start(ui, "C2-procure-switchgear")
    while not s["approvals"]:
        s = ui.post("/api/run")[1]
    code, s = ui.post("/api/crash")
    assert code == 200 and 'class="band restart' in "".join(s["cards"])
    assert s["restarts"] == 1 and s["approvals"]
    assert finish(ui, s, use_next=False)["finished"]


def test_reject_needs_note_and_never_a_traceback(ui):
    s = start(ui, "C2-procure-switchgear")
    while not s["approvals"]:
        s = ui.post("/api/run")[1]
    aid = s["approvals"][0]["id"]
    code, err = ui.post("/api/reject", {"approval_id": aid})
    assert code == 400 and "why" in err["error"]
    code, out = ui.post("/api/reject", {"approval_id": aid, "note": "too dear"})
    assert code in (200, 400) and "Traceback" not in json.dumps(out)
    if code == 200:
        assert "DENIED: too dear" in "".join(out["cards"])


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
        ("/api/load", None, {"raw": b"x" * 70_000}),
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
