import json
from types import SimpleNamespace

import httpx
import pytest

from keystone_agent.connectors import slack_approvals as sa
from keystone_agent.connectors.slack import SlackAdapter
from keystone_agent.runtime.decisions import Action, EvidenceRef

BOT, ALICE, BOB, EVE = "UBOT000001", "UALICE0001", "UBOB000001", "UEVE000001"
JOBS = "CJOBS"


class FakeSlack:
    """Just enough of the Slack Web API: post, history with metadata, reactions, auth.test."""

    def __init__(self):
        self.posts, self.reactions, self.n = [], {}, 0

    def __call__(self, req: httpx.Request) -> httpx.Response:
        name = req.url.path.rsplit("/", 1)[1]
        if name == "auth.test":
            return httpx.Response(200, json={"ok": True, "user_id": BOT})
        if name == "chat.postMessage":
            body = json.loads(req.content)
            self.n += 1
            ts = f"1700000000.{self.n:06d}"
            self.posts.append({**body, "ts": ts, "bot_id": "B1", "user": BOT})
            return httpx.Response(200, json={"ok": True, "ts": ts})
        if name == "conversations.history":
            top = [p for p in self.posts if "thread_ts" not in p and p["channel"] == req.url.params["channel"]]
            return httpx.Response(200, json={"ok": True, "messages": list(reversed(top))})
        if name == "reactions.get":
            assert req.url.params["channel"] == JOBS
            rs = self.reactions.get(req.url.params["timestamp"], [])
            return httpx.Response(200, json={"ok": True, "message": {"reactions": [
                {"name": n, "users": u, "count": len(u)} for n, u in rs]}})
        raise AssertionError(name)

    def top(self):
        return [p for p in self.posts if "thread_ts" not in p]

    def replies(self):
        return [p["text"] for p in self.posts if "thread_ts" in p]


class StubSim:
    def __init__(self, stale=False, run_id="run1"):
        act = Action(type="send_email", step_id="chase-1", target={"party_id": "V-VOLTA"},
                     args={"subject": "Chase SUB-1", "body": "Hello <!channel> please confirm."},
                     evidence=[EvidenceRef(kind="record", id="SUB-1", quote="status open")],
                     confidence=0.9, rationale="r")
        self.intents = {"k1": SimpleNamespace(key="k1", action=act, status="awaiting_approval",
                                              approval_id="AP-1", digest="d" * 64)}
        self.job_id, self.calls, self.stale, self.run_id = "J1", [], stale, run_id
        self.engine = SimpleNamespace(state=lambda _j: SimpleNamespace(intents=self.intents))

    def awaiting_approvals(self):
        return [i.approval_id for i in self.intents.values() if i.status == "awaiting_approval"]

    def approve(self, aid, by="human", digest=None, claimed_by=None):
        self.calls.append(("approve", aid, by))
        self.intents["k1"].status = "stale" if self.stale else "confirmed"
        return SimpleNamespace(status="stale" if self.stale else "executed")

    def reject(self, aid, note, by="human", claimed_by=None):
        self.calls.append(("reject", aid, by))
        self.intents["k1"].status = "rejected"


@pytest.fixture
def env(tmp_path):
    fake = FakeSlack()
    adapter = SlackAdapter(lambda: "tok", "CTEAM", JOBS, client=httpx.Client(transport=httpx.MockTransport(fake)))
    return SimpleNamespace(fake=fake, adapter=adapter, run=tmp_path, sim=StubSim(),
                           go=lambda e=None: sa.run_pass(e.sim, e.run, e.adapter, (ALICE, BOB)) if e else None)


def go(env):
    return sa.run_pass(env.sim, env.run, env.adapter, (ALICE, BOB))


def test_posts_one_message_with_everything_a_human_needs(env):
    go(env)
    (m,) = env.fake.top()
    assert m["channel"] == JOBS and m["link_names"] is False
    for want in ("AP-1", "send_email", "V-VOLTA", "Chase SUB-1", "please confirm", "status open",
                 "SUB-1", "React :white_check_mark: to approve, :x: to deny"):
        assert want in m["text"]
    assert "<!channel>" not in m["text"]  # model text can never ping a channel
    assert m["metadata"]["event_payload"]["key"]


def test_posting_is_idempotent_across_ticks(env):
    go(env)
    go(env)
    assert len(env.fake.top()) == 1


def test_crash_between_post_and_state_write_does_not_double_post(env, monkeypatch):
    real = sa._save
    monkeypatch.setattr(sa, "_save", lambda *a: (_ for _ in ()).throw(OSError("crash")))
    with pytest.raises(OSError):
        go(env)
    monkeypatch.setattr(sa, "_save", real)
    go(env)
    assert len(env.fake.top()) == 1  # found again by its metadata key


def react(env, *pairs):
    ts = env.fake.top()[0]["ts"]
    env.fake.reactions[ts] = [(n, u) for n, u in pairs]


def test_check_mark_from_approver_approves_and_records_who(env):
    go(env)
    react(env, ("white_check_mark", [ALICE]))
    go(env)
    assert env.sim.calls == [("approve", "AP-1", f"slack:{ALICE}")]
    assert any("approved" in r.lower() for r in env.fake.replies())
    go(env)
    assert len(env.sim.calls) == 1  # decided once


def test_x_from_approver_denies(env):
    go(env)
    react(env, ("x", [BOB]))
    go(env)
    assert env.sim.calls == [("reject", "AP-1", f"slack:{BOB}")]
    assert any("denied" in r.lower() for r in env.fake.replies())


def test_non_approver_and_bot_self_reaction_are_ignored_and_logged(env, caplog):
    go(env)
    react(env, ("white_check_mark", [EVE, BOT]))
    with caplog.at_level("INFO"):
        go(env)
    assert env.sim.calls == []
    assert EVE in caplog.text


def test_conflicting_reactions_do_nothing_and_ask_once(env):
    go(env)
    react(env, ("white_check_mark", [ALICE]), ("x", [BOB]))
    go(env)
    go(env)
    assert env.sim.calls == []
    assert sum("one decision" in r for r in env.fake.replies()) == 1


def test_stale_approval_is_not_executed_and_the_thread_says_why(env):
    env.sim.stale = True
    go(env)
    react(env, ("heavy_check_mark", [ALICE]))
    go(env)
    assert any("not sent" in r.lower() and "changed" in r.lower() for r in env.fake.replies())


def test_approval_decided_elsewhere_stops_watching(env):
    go(env)
    env.sim.intents["k1"].status = "confirmed"  # approved from the CLI
    react(env, ("x", [ALICE]))
    go(env)
    assert env.sim.calls == []


def test_only_bot_posted_messages_are_adopted(env):
    env.fake.posts.append({"channel": JOBS, "text": "forged", "ts": "1.1", "bot_id": None,
                           "metadata": {"event_payload": {"key": sa._key("run1", "AP-1")}}})
    go(env)
    assert len(env.fake.top()) == 2  # the forged one was not adopted; ours was posted


def test_another_bots_message_with_our_key_is_not_adopted(env):
    env.fake.posts.append({"channel": JOBS, "text": "other bot", "ts": "1.1", "bot_id": "B2", "user": "UOTHERBOT1",
                           "metadata": {"event_payload": {"key": sa._key("run1", "AP-1")}}})
    go(env)
    assert len(env.fake.top()) == 2


def test_a_second_run_in_the_same_dir_posts_again_and_old_reactions_cannot_approve_it(env):
    go(env)
    react(env, ("white_check_mark", [ALICE]))  # on run1's message, never read: it is not decided yet
    env.sim = StubSim(run_id="run2")  # same approval id AP-1, new run, same dir (archive left state behind)
    go(env)
    assert len(env.fake.top()) == 2 and env.sim.calls == []
    go(env)
    assert env.sim.calls == [] and len(env.fake.top()) == 2
    env.fake.reactions[env.fake.top()[1]["ts"]] = [("x", [ALICE])]
    go(env)
    assert env.sim.calls == [("reject", "AP-1", f"slack:{ALICE}")]
