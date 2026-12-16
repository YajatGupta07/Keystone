from pathlib import Path

import pytest

from keystone_agent.connectors.config import load_config

ROOT = Path(__file__).resolve().parents[2]

GOOD = """
enabled = ["gmail", "slack"]
keystone_email = "keystone@example.test"
slack_team_channel = "C0000000000"

[parties.P-PM]
email = "pm@example.test"
slack_user = "U0000000000"

[parties.V-VOLTA]
email = "Sales@Example.test"
"""


def _write(tmp_path: Path, text: str) -> Path:
    p = tmp_path / "connectors.toml"
    p.write_text(text, encoding="utf-8")
    return p


def test_missing_config_is_none(tmp_path):
    assert load_config(tmp_path / "connectors.toml") is None


def test_default_dir_file_name(tmp_path, monkeypatch):
    from keystone_agent.connectors import config

    monkeypatch.setattr(config, "DEFAULT_DIR", tmp_path)
    assert load_config() is None
    _write(tmp_path, GOOD)
    assert load_config().keystone_email == "keystone@example.test"


@pytest.mark.parametrize(
    "text,key",
    [
        (GOOD + '\nbogus = 1\n', "bogus"),
        (GOOD.replace("[parties.P-PM]", "[parties.P-PM]\nphone = '1'"), "phone"),
        (GOOD.replace('"gmail", "slack"', '"gmail", "sms"'), "sms"),
        (GOOD.replace('"gmail", "slack"', '"gmail", 3'), "enabled"),
        (GOOD.replace("enabled =", "enabled = 5 #"), "enabled"),
        ("enabled = [", "connectors.toml"),
    ],
)
def test_malformed_config_names_key(tmp_path, text, key):
    with pytest.raises(ValueError, match=key):
        load_config(_write(tmp_path, text))


def test_duplicate_identity_across_parties_rejected(tmp_path):
    text = GOOD + '\n[parties.P-X]\nemail = "PM@example.test"\n'
    with pytest.raises(ValueError, match="(?i)pm@example.test"):
        load_config(_write(tmp_path, text))
    text = GOOD + '\n[parties.P-X]\nslack_user = "u0000000000"\n'
    with pytest.raises(ValueError, match="(?i)u0000000000"):
        load_config(_write(tmp_path, text))


def test_party_for_email_case_insensitive(tmp_path):
    cfg = load_config(_write(tmp_path, GOOD))
    assert cfg.party_for_email("PM@EXAMPLE.TEST") == "P-PM"
    assert cfg.party_for_email("sales@example.test") == "V-VOLTA"
    assert cfg.party_for_email("other@example.test") is None
    assert cfg.party_for_slack("u0000000000") == "P-PM"
    assert cfg.party_for_slack("U1") is None
    assert cfg.calendar_id == "primary"


def test_party_for_email_ignores_display_name(tmp_path):
    cfg = load_config(_write(tmp_path, GOOD))
    assert cfg.party_for_email("Ana <pm@example.test>") == "P-PM"
    assert cfg.party_for_email('"pm@example.test" <evil@example.test>') is None
    assert cfg.party_for_email("pm@example.test") == "P-PM"
    assert cfg.party_for_email("P-PM") is None
    assert cfg.party_for_email("") is None


def test_example_file_loads_and_is_synthetic():
    cfg = load_config(ROOT / "connectors.example.toml")
    assert cfg is not None and cfg.parties
    assert cfg.enabled == {"gmail", "calendar", "slack"}
    addrs = [cfg.keystone_email] + [p.email for p in cfg.parties.values()]
    assert all(a and a.endswith("@example.test") for a in addrs)


@pytest.mark.parametrize(
    "addr",
    [
        "pm@example.test, evil@x.test",
        "P-PM <attacker@evil.test>",
        "pm@example.test <evil@x.test>",
    ],
)
def test_party_for_email_rejects_multi_or_spoofed_addresses(tmp_path, addr):
    cfg = load_config(_write(tmp_path, GOOD))
    assert cfg.party_for_email(addr) is None


def test_non_ascii_lookalikes_never_match(tmp_path):
    text = GOOD + '\n[parties.P-K]\nemail = "kim@example.test"\nslack_user = "UK0000000"\n'
    cfg = load_config(_write(tmp_path, text))
    assert cfg.party_for_email("kim@example.test") == "P-K"
    assert cfg.party_for_email("\u212aim@example.test") is None  # Kelvin sign
    assert cfg.party_for_slack("\u212a0000000") is None
    assert cfg.party_for_slack("UK0000000") == "P-K"


@pytest.mark.parametrize(
    "body,field",
    [
        ('email = ""', "email"),
        ('email = "Ana <a@example.test>"', "email"),
        ('email = "a@example.test, b@example.test"', "email"),
        ('email = "\u212aim@example.test"', "email"),
        ('slack_user = ""', "slack_user"),
    ],
)
def test_bad_party_values_name_party_and_field(tmp_path, body, field):
    text = GOOD + f"\n[parties.P-BAD]\n{body}\n"
    with pytest.raises(ValueError, match=rf"{field}.*P-BAD"):
        load_config(_write(tmp_path, text))


def test_team_and_jobs_channel_must_differ(tmp_path):
    same = GOOD.replace('slack_team_channel = "C0000000000"',
                        'slack_team_channel = "C0000000000"\nslack_jobs_channel = "C0000000000"')
    with pytest.raises(ValueError, match="slack_jobs_channel"):
        load_config(_write(tmp_path, same))


def test_slack_approvers_and_webhooks_parse(tmp_path):
    # top-level keys must precede tables
    text = GOOD.replace("[parties.P-PM]", 'slack_approvers = ["U0AAAAAAA1"]\n\n[parties.P-PM]', 1)
    text += '\n[webhooks]\nurl = "https://hooks.example.test/x"\nevents = ["approval_needed"]\n'
    cfg = load_config(_write(tmp_path, text))
    assert cfg.slack_approvers == ("U0AAAAAAA1",)
    assert cfg.webhooks.url == "https://hooks.example.test/x"
    assert cfg.webhooks.events == ("approval_needed",)


def test_webhook_events_default_to_all_and_http_only_for_localhost(tmp_path):
    ok = GOOD + '\n[webhooks]\nurl = "http://127.0.0.1:9/x"\n'
    cfg = load_config(_write(tmp_path, ok))
    assert "job_finished" in cfg.webhooks.events and len(cfg.webhooks.events) == 7
    for bad in ('url = "http://hooks.example.test/x"', 'url = "ftp://x"', "url = 3",
                'url = "https://h.example.test"\nevents = ["nope"]',
                'url = "https://h.example.test"\nsecret = "x"'):
        with pytest.raises(ValueError, match="(?i)webhook|url|events|secret"):
            load_config(_write(tmp_path, GOOD + f"\n[webhooks]\n{bad}\n"))


def test_slack_approvers_must_be_user_ids(tmp_path):
    text = GOOD.replace("[parties.P-PM]", 'slack_approvers = ["bob"]\n\n[parties.P-PM]', 1)
    with pytest.raises(ValueError, match="slack_approvers"):
        load_config(_write(tmp_path, text))
