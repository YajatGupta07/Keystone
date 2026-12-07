import pytest

from keystone_agent.lock import LockHeld, single_writer


def test_second_writer_refused_then_allowed_after_release(tmp_path):
    d = tmp_path / "runs" / "job"
    with single_writer(d), pytest.raises(LockHeld, match="another keystone process"):
        with single_writer(d):
            pass
    with single_writer(d):  # released
        pass
