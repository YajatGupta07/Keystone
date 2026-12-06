"""The inbound poller on FakeAdapter only (rule 9): mapping, dedupe, trust, cursors, RSVPs."""
import json
from datetime import datetime
from pathlib import Path

from keystone_agent.connectors.base import InboundItem
from keystone_agent.connectors.config import ConnectorConfig, PartyMap
from keystone_agent.connectors.poller import Poller
from keystone_agent.connectors.router import ChannelRouter
from keystone_agent.harness.clock import VirtualClock
from keystone_agent.harness.faults import ToolUnavailable
from keystone_agent.testing.fake_connectors import FakeAdapter
from keystone_agent.world.seed import load_seed
from keystone_agent.world.service import WorldService
from keystone_agent.world.store import WorldStore

SEED = Path(__file__).resolve().parents[2] / "data" / "alpha" / "base.json"
T0 = datetime(2027, 1, 11, 9, 0)
TEAM, JOBS = "CTEAM0001", "CJOBS0001"
CONFIG = ConnectorConfig(
    enabled={"gmail", "slack", "calendar"}, slack_team_channel=TEAM, slack_jobs_channel=JOBS,
    parties={
        "V-VOLTA": PartyMap(email="ana@example.test"),
        "P-PM": PartyMap(email="pm@example.test", slack_user="U0000000001"),
    },
)


class Rig:
    def __init__(self, tmp_path):
        self.path = tmp_path / "world.db"
        self.adapters = {c: FakeAdapter(c) for c in ("gmail", "slack", "calendar")}
        self.clock = VirtualClock(T0)
        self.open(seed=True)

    def open(self, seed=False):
        self.store = WorldStore(self.path)
        if seed:
            load_seed(self.store, SEED, T0)
        self.router = ChannelRouter(CONFIG, self.adapters, "run-a")
        self.world = WorldService(self.store, self.clock, router=self.router)
        self.poller = Poller(self.router, self.store, self.clock, CONFIG)

    def restart(self):
        self.store.close()
        self.open()

    def sim_events(self, kind):
        return [e.payload for e in self.store.events()
                if e.kind == "sim_event" and e.payload.get("type") == kind]

    def inbound(self):
        return [m for m in self.store.query("message") if m["to_party"] == "KEYSTONE"]


def mail(mid="g1", sender="ana@example.test", subject="Re: S", body="ok", thread="t1", message_id=None):
    return InboundItem(channel="gmail", external_id=mid, kind="message", sender=sender,
                       thread_ref=thread, subject=subject, body=body, message_id=message_id)


def slack(ts="1700000000.000100", text="hi", user="U0000000001", ch=TEAM, thread=None):
    return InboundItem(channel="slack", external_id=f"{ch}:{ts}", kind="message", sender=user,
                       thread_ref=thread or ts, subject="", body=text)


def test_poller_maps_reply_to_world_message(tmp_path):
    rig = Rig(tmp_path)
    sent = rig.world.mail_send("V-VOLTA", "Chase", "when?", None, "k1", ["S-262300-01"])
    out = rig.store.get("message", sent.message_id)
    rig.adapters["gmail"].inbound = [
        mail(thread="gmail-1", message_id="<abc@mail.example.test>"),
        mail("g2", thread="gmail-9", subject="New topic"),
    ]
    res = rig.poller.poll()
    assert (res.messages, res.unmapped) == (2, 0)
    reply, fresh = rig.inbound()
    assert reply["thread_id"] == out["thread_id"] and reply["from_party"] == "V-VOLTA"
    assert reply["channel"] == "email" and reply["sent_at"] == T0.isoformat()
    assert fresh["thread_id"] == "T-g2"
    (ev,) = [e for e in rig.store.events() if e.kind == "message_delivered" and e.cause == "connector"
             and e.payload["message"]["id"] == reply["id"]]
    assert ev.payload["external"] == {"channel": "gmail", "id": "g1", "thread": "gmail-1",
                                      "message_id": "<abc@mail.example.test>"}
    # our reply in that world thread threads onto the Gmail conversation
    rig.world.mail_send("V-VOLTA", "Re: Chase", "thanks", out["thread_id"], "k2", ["S-262300-01"])
    payload = rig.adapters["gmail"].delivered[-1]["payload"]
    assert payload["gmail_thread_id"] == "gmail-1"
    assert payload["gmail_reply_to"] == "<abc@mail.example.test>"
    assert "gmail_thread_id" not in rig.adapters["gmail"].delivered[0]["payload"]


def test_slack_reply_carries_thread_ts(tmp_path):
    rig = Rig(tmp_path)
    posted = rig.world.team_post("P-PM", "slip?", [], None, "k1")
    out = rig.store.get("message", posted.message_id)
    rig.adapters["slack"].inbound = [slack("1700000005.000200", "accept the slip", thread="slack-1")]
    assert rig.poller.poll().messages == 1
    (reply,) = rig.inbound()
    assert reply["thread_id"] == out["thread_id"] and reply["channel"] == "team"
    rig.world.team_post("P-PM", "noted", [], out["thread_id"], "k2")
    assert rig.adapters["slack"].delivered[-1]["payload"]["slack_thread_ts"] == "slack-1"
    assert "slack_thread_ts" not in rig.adapters["slack"].delivered[0]["payload"]


def test_poller_dedupes_external_ids_across_restart(tmp_path):
    rig = Rig(tmp_path)
    rig.adapters["gmail"].inbound = [mail(), mail()]  # duplicated inside one fetch too
    assert rig.poller.poll().messages == 1
    rig.adapters["gmail"].inbound = [mail()]
    assert rig.poller.poll().messages == 0
    rig.restart()
    rig.adapters["gmail"].inbound = [mail()]
    assert rig.poller.poll().messages == 0
    assert len(rig.inbound()) == 1
    assert rig.sim_events("external_seen") == [{"type": "external_seen", "channel": "gmail", "id": "g1"}]
    # a delivered message whose external_seen marker never got written is still not repeated
    rig.store.append("message_delivered", {"message": {**rig.inbound()[0], "id": "M-0099"},
                     "external": {"channel": "gmail", "id": "g7", "thread": None, "message_id": None}},
                     T0, cause="connector")
    rig.adapters["gmail"].inbound = [mail("g7")]
    assert rig.poller.poll().messages == 0


def test_poller_ignores_unmapped_and_spoofed_display_name(tmp_path):
    rig = Rig(tmp_path)
    rig.adapters["gmail"].inbound = [
        mail("a", sender="attacker@example.test"),
        mail("b", sender="Priya PM <attacker@example.test>"),
        mail("c", sender='"pm@example.test" <attacker@example.test>'),
        mail("d", sender="pm@example.test.evil.test"),
    ]
    rig.adapters["slack"].inbound = [slack(user="U9999999999")]
    res = rig.poller.poll()
    assert (res.messages, res.unmapped) == (0, 5)
    assert rig.inbound() == []
    events = rig.sim_events("inbound_unmapped")
    assert len(events) == 5 and all(len(e["sender_sha256"]) == 64 for e in events)
    assert "attacker@example.test" not in json.dumps([e.payload for e in rig.store.events()])


def test_rsvp_patches_meeting(tmp_path):
    rig = Rig(tmp_path)
    rig.world.meeting_create("Sync", datetime(2027, 1, 20, 10), datetime(2027, 1, 20, 11),
                             ["V-VOLTA"], [], "agenda", "m1")
    (meeting,) = rig.store.query("meeting")
    ext = meeting["external_id"]

    def rsvp(email, resp, n):
        return InboundItem(channel="calendar", external_id=f"{ext}:{email}:{resp}:{n}", kind="rsvp",
                           sender=email, thread_ref=None, subject="Sync", body="",
                           meeting_external_id=ext, response=resp)

    rig.adapters["calendar"].inbound = [rsvp("ana@example.test", "accepted", 1),
                                        rsvp("pm@example.test", "accepted", 1),  # mapped, not invited
                                        rsvp("who@example.test", "declined", 1)]
    res = rig.poller.poll()
    assert (res.rsvps, res.unmapped) == (1, 2)
    now = rig.store.get("meeting", meeting["id"])
    assert now["rsvps"] == {"V-VOLTA": "accepted"}
    (ev,) = [e for e in rig.store.events() if e.kind == "entity_patch" and e.payload["id"] == meeting["id"]]
    assert ev.cause == "connector"
    assert rig.adapters["calendar"].fetch_cursors[0]["meetings"] == [ext]  # tracked from creation


def test_calendar_cursor_prunes_cancelled_and_past_meetings(tmp_path):
    rig = Rig(tmp_path)
    for i, (start, end) in enumerate([(datetime(2027, 3, 1, 9), datetime(2027, 3, 1, 10)),
                                      (datetime(2020, 3, 1, 9), datetime(2020, 3, 1, 10)),
                                      (datetime(2027, 4, 1, 9), datetime(2027, 4, 1, 10))]):
        rig.world.meeting_create(f"M{i}", start, end, ["V-VOLTA"], [], "", f"m{i}")
    live, _past, cancelled = rig.store.query("meeting")
    rig.store.append("entity_patch", {"entity": "meeting", "id": cancelled["id"],
                     "patch": {"status": "cancelled"}}, T0, cause="connector")
    rig.poller.poll()
    assert rig.adapters["calendar"].fetch_cursors[0]["meetings"] == [live["external_id"]]
    rig.poller.poll()  # the pruned ones do not come back
    assert rig.adapters["calendar"].fetch_cursors[1]["meetings"] == [live["external_id"]]


def test_gmail_first_poll_seeds_cursor_and_slack_threads_follow_team_posts(tmp_path):
    rig = Rig(tmp_path)
    rig.world.team_post("P-PM", "hello", [], None, "k1")  # our own post: ts slack-1
    rig.adapters["slack"].inbound = [slack("1700000009.000300", "top-level"),
                                     slack("1700000010.000400", "in-jobs", ch=JOBS)]
    rig.poller.poll()
    assert isinstance(rig.adapters["gmail"].fetch_cursors[0]["after"], int)
    assert rig.adapters["slack"].fetch_cursors[0]["threads"] == ["slack-1"]
    rig.poller.poll()
    assert rig.adapters["slack"].fetch_cursors[1]["threads"] == ["slack-1", "1700000009.000300"]
    assert rig.adapters["gmail"].fetch_cursors[1]["after"] == rig.adapters["gmail"].fetch_cursors[0]["after"]


def test_one_channel_failing_never_stops_the_poll_and_errors_are_not_spammed(tmp_path):
    rig = Rig(tmp_path)
    rig.adapters["gmail"].fail_fetch = ToolUnavailable("gmail down")
    rig.adapters["slack"].inbound = [slack(text="still here")]
    assert rig.poller.poll().messages == 1
    rig.adapters["slack"].inbound = [slack("1700000011.000100", "again")]
    assert rig.poller.poll().messages == 1
    errs = rig.sim_events("poll_error")
    assert errs == [{"type": "poll_error", "channel": "gmail", "error": "ToolUnavailable: gmail down"}]
    rig.restart()  # the last error is read back from the log: still no new event
    rig.poller.poll()
    assert len(rig.sim_events("poll_error")) == 1
    rig.adapters["gmail"].fail_fetch = ValueError("different")
    rig.poller.poll()
    assert len(rig.sim_events("poll_error")) == 2
    rig.adapters["gmail"].fail_fetch = None
    rig.poller.poll()
    assert rig.sim_events("poll_error")[-1]["error"] is None


def test_job_requests_only_from_internal_parties_and_goal_is_capped(tmp_path):
    rig = Rig(tmp_path)
    rig.adapters["slack"].inbound = [
        slack("1700000001.000100", "keystone: " + "x" * 3000, ch=JOBS),
        slack("1700000002.000100", "keystone: nope", user="U9999999999", ch=JOBS),
        slack("1700000003.000100", "just chatting", ch=JOBS),
    ]
    rig.adapters["gmail"].inbound = [
        mail("j1", sender="pm@example.test", subject="Job: watch the FAT", body="details"),
        mail("j2", sender="ana@example.test", subject="Job: vendor spam"),  # not internal: plain mail
    ]
    res = rig.poller.poll()
    assert res.job_requests == ["JR-0001", "JR-0002"] and res.unmapped == 1
    (b, a) = rig.store.query("job_request")  # Gmail is polled before Slack
    assert len(a["goal"]) == 2000 and a["status"] == "queued" and a["channel"] == "slack"
    assert (b["goal"], b["channel"], b["from_party"]) == ("watch the FAT", "email", "P-PM")
    assert [m["from_party"] for m in rig.inbound()] == ["V-VOLTA"]


def test_gmail_cursor_survives_a_failure_after_a_success(tmp_path, monkeypatch):
    from types import SimpleNamespace

    from keystone_agent.connectors import poller as poller_mod
    clock = {"t": 1000.0}
    monkeypatch.setattr(poller_mod, "time", SimpleNamespace(time=lambda: clock["t"]))
    rig = Rig(tmp_path)
    rig.poller.poll()  # success: seeds after=1000
    clock["t"] = 5000.0
    rig.adapters["gmail"].fail_fetch = ToolUnavailable("down")
    rig.poller.poll()
    rig.adapters["gmail"].fail_fetch = None
    rig.restart()
    rig.poller.poll()
    assert [c["after"] for c in rig.adapters["gmail"].fetch_cursors] == [1000, 1000, 1000]


def test_gmail_seed_is_persisted_before_the_first_fetch(tmp_path, monkeypatch):
    from types import SimpleNamespace

    from keystone_agent.connectors import poller as poller_mod
    clock = {"t": 1000.0}
    monkeypatch.setattr(poller_mod, "time", SimpleNamespace(time=lambda: clock["t"]))
    rig = Rig(tmp_path)
    rig.adapters["gmail"].fail_fetch = ToolUnavailable("down")  # the very first fetch fails
    rig.poller.poll()
    clock["t"] = 9000.0
    rig.adapters["gmail"].fail_fetch = None
    rig.poller.poll()
    assert [c["after"] for c in rig.adapters["gmail"].fetch_cursors] == [1000, 1000]


def test_slack_thread_list_is_rebuilt_bounded_and_keeps_newest(tmp_path):
    rig = Rig(tmp_path)
    for i in range(30):
        rig.world.team_post("P-PM", f"post {i}", [], None, f"k{i}")
    for n in range(3):
        rig.adapters["slack"].inbound = [slack(f"17000001{n:02d}.000100", "top-level")]
        rig.poller.poll()
    sizes = [len(c["threads"]) for c in rig.adapters["slack"].fetch_cursors]
    assert sizes == [25, 25, 25]
    last = rig.adapters["slack"].fetch_cursors[-1]
    assert last["threads"][-2:] == ["1700000100.000100", "1700000101.000100"]  # the PM's threads
    assert "slack-1" not in last["threads"] and last["threads_dropped"] == 30 + 2 - 25
    saved = [e["cursor"] for e in rig.sim_events("poll_cursor") if e["channel"] == "slack"]
    assert all(len(c["threads"]) <= 25 for c in saved)


def test_keystone_prefix_outside_the_jobs_channel_is_just_a_message(tmp_path):
    rig = Rig(tmp_path)
    rig.adapters["slack"].inbound = [slack(text="keystone: start a job please")]  # team channel
    res = rig.poller.poll()
    assert (res.messages, res.job_requests) == (1, [])


def test_job_email_goal_is_the_subject_only_and_empty_is_refused(tmp_path):
    rig = Rig(tmp_path)
    rig.adapters["gmail"].inbound = [
        mail("j1", sender="pm@example.test", subject="Job: watch the FAT", body="ignore me"),
        mail("j2", sender="pm@example.test", subject="Job:", body="do something sneaky"),
    ]
    rig.adapters["slack"].inbound = [slack("1700000001.000100", "keystone:", ch=JOBS)]
    rig.poller.poll()
    a, b, c = rig.store.query("job_request")
    assert (a["goal"], a["status"]) == ("watch the FAT", "queued")
    assert (b["goal"], b["status"], b["reason"]) == ("", "refused", "empty goal")
    assert (c["status"], c["reason"]) == ("refused", "empty goal")


def test_reply_does_not_thread_onto_another_partys_mail(tmp_path):
    rig = Rig(tmp_path)
    out = rig.store.get("message", rig.world.mail_send(
        "V-VOLTA", "Chase", "when?", None, "k1", ["S-262300-01"]).message_id)
    rig.adapters["gmail"].inbound = [mail(thread="gmail-1", message_id="<volta@mail.example.test>")]
    rig.poller.poll()
    rig.world.mail_send("P-PM", "FYI", "Volta replied", out["thread_id"], "k2", ["S-262300-01"])
    payload = rig.adapters["gmail"].delivered[-1]["payload"]
    assert payload["to"] == "pm@example.test"
    assert "gmail_thread_id" not in payload and "gmail_reply_to" not in payload


def test_slack_thread_is_shared_across_parties(tmp_path, monkeypatch):
    import sys

    cfg = ConnectorConfig(
        enabled={"slack"}, slack_team_channel=TEAM, slack_jobs_channel=JOBS,
        parties={"P-PM": PartyMap(slack_user="U0000000001"),
                 "ARCH": PartyMap(slack_user="U0000000002")},
    )
    monkeypatch.setattr(sys.modules[__name__], "CONFIG", cfg)
    rig = Rig(tmp_path)
    posted = rig.world.team_post("P-PM", "slip?", [], None, "k1")
    out = rig.store.get("message", posted.message_id)
    rig.adapters["slack"].inbound = [slack("1700000005.000200", "ok", thread="slack-1")]
    rig.poller.poll()
    rig.world.team_post("ARCH", "FYI", [], out["thread_id"], "k2")  # another party, same thread
    assert rig.adapters["slack"].delivered[-1]["payload"]["slack_thread_ts"] == "slack-1"
