"""Helper for test_resume: a Simulation that SIGKILLs itself right after a real delivery.

Run as ``python _kill_child.py <workdir> <delivered.json>``. The mapped FakeAdapter keeps its
``delivered`` list in a JSON file (the "real channel" outlives the process). No network.
"""
import json
import os
import signal
import sys
from datetime import datetime, timedelta
from pathlib import Path

from keystone_agent.connectors.config import ConnectorConfig, PartyMap
from keystone_agent.harness import simulation
from keystone_agent.harness.scenario import load_scenario
from keystone_agent.llm.gateway import FakeProvider, Gateway
from keystone_agent.testing.fake_connectors import FakeAdapter
from keystone_agent.testing.fake_policy import a3_fake_responder

A3 = Path(__file__).resolve().parents[2] / "scenarios" / "A3-late-submittals.yaml"
START = datetime(2027, 1, 11, 9, 0)
CONFIG = ConnectorConfig(
    enabled={"gmail"}, keystone_email="keystone@example.test",
    parties={"V-VOLTA": PartyMap(email="volta@example.test")},
)


class PersistentFake(FakeAdapter):
    def __init__(self, path: Path) -> None:
        super().__init__("gmail")
        self.path = Path(path)
        if self.path.exists():
            self.delivered = json.loads(self.path.read_text())

    def deliver(self, kind: str, payload: dict, key: str) -> str:
        ext_id = super().deliver(kind, payload, key)
        self.path.write_text(json.dumps(self.delivered))
        return ext_id


def gw() -> Gateway:
    return Gateway(FakeProvider(a3_fake_responder), mode="live", cassette=None, pricing={})


class KillHook(simulation.CrashHook):
    def __call__(self, point: str) -> None:
        if point == "after_deliver:send_email":
            os.kill(os.getpid(), signal.SIGKILL)


if __name__ == "__main__":
    workdir, delivered = Path(sys.argv[1]), Path(sys.argv[2])
    simulation.CrashHook = KillHook
    s = simulation.Simulation(load_scenario(A3), workdir, gw(), gw(), auto_approve=False,
                              connectors=(CONFIG, {"gmail": PersistentFake(delivered)}))
    s.start_job()
    s.step_until(START + timedelta(hours=6))
    for aid in s.awaiting_approvals():
        s.approve(aid)  # the real send happens here; the process dies right after it
    sys.exit("the child was never killed")
