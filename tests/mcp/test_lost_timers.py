"""A provider outage mid-instant must not lose the other timers due at that instant."""

import pytest
from mcp import Client
from test_servers import REPO, call, fake_config

from keystone_agent.host import Host
from keystone_agent.llm.gateway import LLMUnavailable
from keystone_agent.mcp.keystone_server import build_keystone_server
from keystone_agent.testing import fake_policy
from keystone_agent.testing.fake_policy import a3_fake_responder


@pytest.mark.anyio
async def test_injected_reply_survives_an_outage_at_the_same_instant(tmp_path, monkeypatch):
    host = Host(fake_config(tmp_path), tmp_path / "runs", mode="live", repo_root=REPO)
    down = {"v": False}

    def resp(m):
        if down["v"]:
            raise LLMUnavailable("down", retry_after_s=5)
        return a3_fake_responder(m)

    monkeypatch.setattr(fake_policy, "a3_fake_responder", resp)
    async with Client(build_keystone_server(host)) as c:
        await call(c, "sim_load_scenario", {"scenario_id": "A3"})
        await call(c, "start_job")
        await call(c, "sim_inject", {"kind": "kill_restart"})
        await call(c, "sim_inject", {"kind": "vendor_reply", "party_id": "V-STEADY",
            "body": "Hello, we will resubmit S-263353-01 on 2027-01-19. Kenji (synthetic)"})  # fmt: skip
        down["v"] = True
        adv = await call(c, "sim_advance", {"hours": 1})
        assert adv["stopped"] == "provider_unavailable"
        assert (await call(c, "sim_status"))["stopped"] == "provider_unavailable"
        down["v"] = False
        for _ in range(5):
            await call(c, "sim_advance", {"hours": 2})
        delivered = [e for e in host.sim.store.events() if e.cause == "inject" and e.kind == "message_delivered"]
        assert delivered, "injected vendor reply silently lost"
    host.close()
