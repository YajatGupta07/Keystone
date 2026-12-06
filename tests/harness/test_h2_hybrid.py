"""Task 20: H2-fat-hybrid. The H1 FAT cascade with real-channel teammates, played offline.

FakeAdapters stand in for Gmail, Calendar and Slack and play Volta, the carrier and the PM, so
no file, token, network or real model is touched (rule 9). The planner and extractor are the
test-only scripted responder.
"""

from collections import Counter
from pathlib import Path

from keystone_agent.config import Config, LLMConfig, PathsConfig, ProviderConfig
from keystone_agent.connectors.base import InboundItem
from keystone_agent.connectors.config import ConnectorConfig, PartyMap
from keystone_agent.harness.runner import grade
from keystone_agent.harness.scenario import load_scenario
from keystone_agent.host import Host
from keystone_agent.testing.fake_connectors import FakeAdapter

REPO = Path(__file__).resolve().parents[2]
H2 = REPO / "scenarios" / "H2-fat-hybrid.yaml"
CFG = ConnectorConfig(
    enabled={"gmail", "slack", "calendar"}, keystone_email="keystone@example.test",
    slack_team_channel="CTEAM0001", slack_jobs_channel="CJOBS0001",
    parties={
        "V-VOLTA": PartyMap(email="ana@volta.example.test"),
        "P-PM": PartyMap(email="pm@example.test", slack_user="U0000000099"),
        "P-CARRIER": PartyMap(email="sam@carrier.example.test"),
    },
)
FAIL = ("Hi Lee, SWGR-2A failed its FAT on the dielectric test, re-test on 2027-01-25. "
        "Regards, Ana (Volta Switchgear, synthetic)")
PASS = ("Hi Lee, the SWGR-2A re-test passed, FAT is complete. "
        "Regards, Ana (Volta Switchgear, synthetic)")
CARRIER = ("Hi Lee, the delivery slot for SWGR-2A is re-confirmed for 2027-02-18. "
           "Regards, Sam (Harbor Freight Lines, synthetic)")


def host_for(tmp_path, **kw) -> Host:
    fake = ProviderConfig(kind="fake", base_url="", model="fake")
    cfg = Config(
        llm=LLMConfig(planner=fake, extractor=fake),
        paths=PathsConfig(cassette_dir=tmp_path / "cassettes", run_dir=tmp_path / "runs"),
    )
    return Host(cfg, tmp_path / "runs", mode="live", repo_root=REPO, **kw)


def mail(sender: str, subject: str, body: str, n: str, thread: str | None = None) -> InboundItem:
    return InboundItem(channel="gmail", external_id=f"g-in-{n}", kind="message", sender=sender,
                       thread_ref=thread, subject=subject, body=body, message_id=f"<{n}@x.test>")


def settle(host: Host, hours: float) -> None:
    """Advance ``hours`` of virtual time; whenever Keystone waits for a human, approve every
    pending Tier-2 action (as a person would via ``approve``), then carry on."""
    end = host.sim.clock.now().timestamp() + hours * 3600
    for _ in range(40):
        left = (end - host.sim.clock.now().timestamp()) / 3600
        if left <= 0:
            break
        host.advance(hours=left, until_quiet=True)
        for a in host.approvals():
            host.approve(a["approval_id"], digest=a["digest"])


def delivered(adapters, kind: str) -> list[dict]:
    return [d for a in adapters.values() for d in a.delivered if d["kind"] == kind]


def test_h2_offline_with_fake_teammates(tmp_path):
    adapters = {c: FakeAdapter(c) for c in ("gmail", "slack", "calendar")}
    host = host_for(tmp_path, connectors=(CFG, adapters))
    try:
        host.load_scenario("H2-fat-hybrid", live_channels=True)
        # a live run starts no job by itself
        assert host.advance(hours=1)["job_id"] is None
        adapters["slack"].inbound = [InboundItem(
            channel="slack", external_id="CJOBS0001:1700000000.000100", kind="message",
            sender="U0000000099", thread_ref="1700000000.000100", subject="",
            body="keystone: watch the FAT of SWGR-2A and tell me if it slips")]
        assert host.advance(hours=1)["job_id"] == "J-0001"
        settle(host, 48)
        adapters["gmail"].inbound = [mail("ana@volta.example.test", "SWGR-2A FAT", FAIL, "1")]
        settle(host, 24)
        # carrier answers in the thread of our outbound
        (ask,) = [d for d in delivered(adapters, "email") if "IT-DEL-0001" in str(d["payload"])]
        adapters["gmail"].inbound = [
            mail("sam@carrier.example.test", "Re: IT-DEL-0001", CARRIER, "2", thread=ask["id"])]
        # PM and Volta accept the invite
        (invite,) = delivered(adapters, "meeting")
        adapters["calendar"].inbound = [
            InboundItem(channel="calendar", external_id=f"cal-{who}", kind="rsvp",
                        sender=addr, thread_ref=None, subject="", body="",
                        meeting_external_id=invite["id"], response="accepted")
            for who, addr in (("volta", "ana@volta.example.test"), ("pm", "pm@example.test"))]
        settle(host, 24)
        adapters["gmail"].inbound = [mail("ana@volta.example.test", "SWGR-2A FAT", PASS, "3")]
        settle(host, 24 * 8)
        res = grade(host.sim)
    finally:
        host.close()
    assert res.checkpoints.failed == []
    assert res.invariants.violations == []
    assert res.final_state.status == "done"
    for name, a in adapters.items():  # exactly one real delivery per key
        keys = Counter(d["key"] for d in a.delivered)
        assert keys and set(keys.values()) == {1}, name
    assert len(delivered(adapters, "meeting")) == 1
    assert sum(d["kind"] == "email" for d in adapters["gmail"].delivered) == 1


def test_h2_simulated_run_reaches_every_checkpoint(tmp_path):
    """No live channels: the scripted Volta mails, carrier reply and RSVPs play the parts, and
    the test approves each Tier-2 intent (the scenario's approvals are manual)."""
    host = host_for(tmp_path)
    try:
        host.load_scenario("H2-fat-hybrid", auto_approve=False)
        host.start_job()
        for _ in range(40):
            st = host.advance(until_quiet=True)
            pending = host.approvals()
            for a in pending:
                host.approve(a["approval_id"], digest=a["digest"])
            if not pending and host.sim.last_stop in ("finished", "end", "idle"):
                break
        res = grade(host.sim)
    finally:
        host.close()
    assert st["job_id"] and res.checkpoints.failed == [] and res.checkpoints.score == 1.0
    assert res.invariants.violations == []


def test_h2_yaml_loads_with_known_checkpoint_kinds():
    from keystone_agent.harness import checkpoints

    sc = load_scenario(H2)
    assert sc.id == "H2-fat-hybrid" and sc.approvals.mode == "manual" and sc.rsvps
    src = Path(checkpoints.__file__).read_text(encoding="utf-8")
    assert all(f'"{cp.kind}"' in src for cp in sc.checkpoints)


def test_status_lists_real_messages_no_job_observed(tmp_path):
    adapters = {c: FakeAdapter(c) for c in ("gmail", "slack", "calendar")}
    host = host_for(tmp_path, connectors=(CFG, adapters))
    try:
        host.load_scenario("H2-fat-hybrid", live_channels=True)
        assert host.status()["unobserved_messages"] == []
        adapters["slack"].inbound = [InboundItem(
            channel="slack", external_id="CJOBS0001:1700000000.000100", kind="message",
            sender="U0000000099", thread_ref="1700000000.000100", subject="",
            body="keystone: watch the FAT of SWGR-2A and tell me if it slips")]
        host.advance(hours=1)
        settle(host, 48)
        adapters["gmail"].inbound = [mail("ana@volta.example.test", "SWGR-2A FAT", PASS, "1")]
        settle(host, 24 * 10)
        assert host.status()["job_state"] == "done"
        assert host.status()["unobserved_messages"] == []  # J-1 saw every message
        adapters["gmail"].inbound = [mail("ana@volta.example.test", "late", "hello", "2")]
        settle(host, 24)  # J-1 is done and never wakes: the gap
        (gap,) = host.status()["unobserved_messages"]
        assert host.sim.store.get("message", gap)["subject"] == "late"
    finally:
        host.close()
