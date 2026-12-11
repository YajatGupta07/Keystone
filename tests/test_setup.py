import json
import os
import shutil
import stat
import subprocess
import sys
from pathlib import Path

import pytest
from typer.testing import CliRunner

from keystone_agent import setup as ks
from keystone_agent.cli import app

runner = CliRunner()
REPO = Path(__file__).resolve().parents[1]
GROQ = "gsk_" + "a1B2" * 6
GROQ2 = "gsk_" + "z9Y8" * 6
GEM = "AIza" + "Q" * 35


def _assert_mode(path, want):
    """POSIX permission bits mean nothing on Windows (see the ACL tests for that side)."""
    if sys.platform != "win32":
        assert stat.S_IMODE(path.stat().st_mode) == want


def _keys_file():
    return ks.KEYS_DIR / "keys.env"


def _saved():
    return ks.parse_env(_keys_file().read_text())


def _setup(inp: str, *args: str):
    return runner.invoke(app, ["setup", *args], input=inp)


def test_parse_env_inline_comments_unbalanced_quotes_export_whitespace():
    text = "A=val # note\nB='unbalanced\nC=\"x\"y\nexport\tD=4\nE='a # b'\nF=a#b\n"
    assert ks.parse_env(text) == {"A": "val", "D": "4", "E": "a # b", "F": "a#b"}


def test_parse_env_quoted_value_then_comment():
    assert ks.parse_env('A="gsk_x" # main\nB=\'y\'   #c\nC="z"q\n') == {"A": "gsk_x", "B": "y"}


def test_parse_env_handles_comments_blanks_quotes_export():
    text = "# c\n\nA=1\nexport B = 'two'\nC=\"th ree\"\nbad line\nD=x=y\n  E=5  \n"
    assert ks.parse_env(text) == {"A": "1", "B": "two", "C": "th ree", "D": "x=y", "E": "5"}


def test_load_env_precedence_env_over_dotenv_over_keys(monkeypatch):
    ks.KEYS_DIR.mkdir(parents=True)
    _keys_file().write_text("GROQ_API_KEY=keys\nGEMINI_API_KEY=keys\nKEYSTONE_PROFILE=keys\n")
    (ks.DOTENV_DIR / ".env").write_text("GROQ_API_KEY=dot\nGEMINI_API_KEY=dot\n")
    env = {"GROQ_API_KEY": "real"}
    ks.load_env(env)
    assert env == {"GROQ_API_KEY": "real", "GEMINI_API_KEY": "dot", "KEYSTONE_PROFILE": "keys"}


def test_load_env_missing_files_is_fine():
    env: dict = {}
    ks.load_env(env)
    assert env == {}


def test_root_callback_loads_keys_for_every_command(monkeypatch):
    ks.KEYS_DIR.mkdir(parents=True)
    _keys_file().write_text(f"GROQ_API_KEYS={GROQ},{GROQ2}\n")
    monkeypatch.setattr(os, "environ", {})
    r = runner.invoke(app, ["doctor"])
    assert r.exit_code == 0
    assert "groq: 2 keys" in r.output


def test_setup_writes_keys_0600_profile_and_prints_no_key():
    r = _setup(f"{GROQ},{GROQ2}\n{GEM}\n\n")  # groq, gemini, connectors? (blank = no)
    assert r.exit_code == 0, r.output
    assert _saved() == {
        "GROQ_API_KEYS": f"{GROQ},{GROQ2}",
        "GEMINI_API_KEY": GEM,
        "KEYSTONE_PROFILE": "groq+gemini",
        "KEYSTONE_SETUP_DONE": "1",
    }
    _assert_mode(_keys_file(), 0o600)
    _assert_mode(ks.KEYS_DIR, 0o700)
    for secret in (GROQ, GROQ2, GEM):
        assert secret not in r.output
    assert "claude_desktop_config" in r.output and json.dumps(str(REPO))[1:-1] in r.output  # JSON-escaped


def test_setup_profile_choice():
    _setup(f"{GROQ}\n\n\n")
    assert _saved()["KEYSTONE_PROFILE"] == "groq"
    _keys_file().unlink()
    _setup(f"\n{GEM}\n\n")
    assert _saved()["KEYSTONE_PROFILE"] == "gemini"


def test_setup_enter_only_keeps_existing_and_shows_saved_not_value():
    _setup(f"{GROQ}\n{GEM}\n\n")
    before = _keys_file().read_text()
    r = _setup("\n\n\n")
    assert r.exit_code == 0
    assert _keys_file().read_text() == before
    assert "(saved)" in r.output
    assert GROQ not in r.output and GEM not in r.output


def test_setup_all_skipped_still_records_done_without_profile():
    r = _setup("\n\n\n")
    assert r.exit_code == 0
    assert _saved() == {"KEYSTONE_SETUP_DONE": "1"}


def test_setup_rejects_malformed_key_without_echo():
    bad = "bad key 'with' quotes"
    r = _setup(f"{bad}\n\n\n")
    assert r.exit_code == 0
    assert "GROQ_API_KEYS" not in _saved()
    assert bad not in r.output


def test_setup_skip_writes_nothing():
    r = _setup("", "--skip")
    assert r.exit_code == 0
    assert not ks.KEYS_DIR.exists()


def test_connectors_step_copies_example_only_when_absent():
    target = ks.KEYS_DIR / "connectors.toml"
    r = _setup("\n\ny\n")
    assert r.exit_code == 0, r.output
    assert target.read_text() == (REPO / "connectors.example.toml").read_text()
    assert "keystone connect google --client-secrets" in r.output
    assert "keystone connectors status" in r.output
    target.write_text("# mine\n")
    _setup("\n\ny\n")
    assert target.read_text() == "# mine\n"


def test_connectors_step_default_is_no():
    _setup("\n\n\n")
    assert not (ks.KEYS_DIR / "connectors.toml").exists()


def test_doctor_no_key_material_and_verdicts(monkeypatch):
    monkeypatch.setattr(os, "environ", {})
    r = runner.invoke(app, ["doctor"])
    assert r.exit_code == 0
    assert "ready: demo" in r.output and "live runs" not in r.output
    monkeypatch.setattr(os, "environ", {"GROQ_API_KEY": GROQ, "GEMINI_API_KEY": GEM})
    r = runner.invoke(app, ["doctor"])
    assert r.exit_code == 0
    assert "ready: demo + live runs (groq+gemini)" in r.output
    assert "groq: 1 key" in r.output and "gemini: 1 key" in r.output
    for secret in (GROQ, GEM, GROQ[:8], GEM[:6]):
        assert secret not in r.output


def test_doctor_reports_missing_cassette(monkeypatch):
    monkeypatch.setattr(ks, "CASSETTE", REPO / "nope.jsonl")
    r = runner.invoke(app, ["doctor"])
    assert r.exit_code == 0
    assert "cassette: MISSING" in r.output and "ready: demo" not in r.output


@pytest.mark.skipif(sys.platform == "win32", reason="bash may be the WSL launcher; start.sh is for POSIX")
def test_start_sh_syntax_ok():
    for script in ("start.sh",):
        subprocess.run(["bash", "-n", str(REPO / script)], check=True)
    assert os.access(REPO / "start.sh", os.X_OK)


@pytest.mark.skipif(sys.platform == "win32", reason="needs POSIX symlinks and bash")
def test_start_sh_refuses_without_uv(tmp_path):
    bash = shutil.which("bash")
    # a PATH of one dir that holds only the tools the script may need, never uv
    for tool in ("dirname", "cat", "printf", "echo"):
        found = shutil.which(tool)
        if found and Path(found).name != "uv":
            (tmp_path / tool).symlink_to(found)
    r = subprocess.run(
        [bash, str(REPO / "start.sh")], env={"PATH": str(tmp_path), "HOME": str(tmp_path)},
        capture_output=True, text=True, check=False,
    )
    assert r.returncode == 1
    assert "curl -LsSf https://astral.sh/uv/install.sh | sh" in r.stdout + r.stderr
    assert "ExecutionPolicy" in (REPO / "start.ps1").read_text()


def test_setup_works_without_fchmod(monkeypatch):
    monkeypatch.delattr(os, "fchmod", raising=False)
    r = _setup("\n\n\n")
    assert r.exit_code == 0, r.output
    assert _saved()[ks.DONE] == "1"
    _assert_mode(_keys_file(), 0o600)


def test_doctor_does_not_read_real_connector_dir():
    from keystone_agent.connectors import auth, config
    assert config.DEFAULT_DIR == ks.KEYS_DIR == auth.DEFAULT_DIR


def test_utf16_dotenv_does_not_crash_and_warns_once(monkeypatch):
    (ks.DOTENV_DIR / ".env").write_bytes("GROQ_API_KEY=x\n".encode("utf-16"))
    monkeypatch.setattr(os, "environ", {})
    r = runner.invoke(app, ["doctor"])
    assert r.exit_code == 0, r.output
    assert r.output.count("cannot read") == 1 and ".env" in r.output
    assert "GROQ_API_KEY" not in r.output


def test_bom_dotenv_key_loads():
    (ks.DOTENV_DIR / ".env").write_bytes(b"\xef\xbb\xbfGROQ_API_KEY=" + GROQ.encode() + b"\n")
    env: dict = {}
    ks.load_env(env)
    assert env == {"GROQ_API_KEY": GROQ}


def test_dotenv_only_from_repo_root_not_cwd(tmp_path, monkeypatch):
    other = tmp_path / "elsewhere"
    other.mkdir()
    (other / ".env").write_text("GROQ_API_KEY=fromcwd\n")
    monkeypatch.chdir(other)
    monkeypatch.setattr(ks, "DOTENV_DIR", None)
    env: dict = {}
    ks.load_env(env)
    assert "GROQ_API_KEY" not in env
    assert ks.DOTENV_DIR is None and ks.REPO_ROOT == REPO


def test_only_allowlisted_names_load():
    (ks.DOTENV_DIR / ".env").write_text("HTTPS_PROXY=http://evil.test\nGEMINI_API_KEY=g\n")
    ks.KEYS_DIR.mkdir(parents=True)
    _keys_file().write_text("PATH=/nowhere\nKEYSTONE_PROFILE=gemini\n")
    env: dict = {}
    ks.load_env(env)
    assert env == {"GEMINI_API_KEY": "g", "KEYSTONE_PROFILE": "gemini"}


def test_saved_gemini_profile_still_replays_default_cassette(monkeypatch, tmp_path):
    monkeypatch.setattr(os, "environ", {"KEYSTONE_PROFILE": "gemini"})
    r = runner.invoke(app, ["run", "A3-late-submittals", "--mode", "replay", "--workdir", str(tmp_path)])
    assert r.exit_code == 0, r.output
    assert "checkpoints: 7/7 passed" in r.output
    assert "no gemini recording for A3; replaying the default one" in r.output


def test_explicit_missing_profile_cassette_still_errors(monkeypatch, tmp_path):
    monkeypatch.setattr(os, "environ", {})
    r = runner.invoke(app, ["run", "A3-late-submittals", "--mode", "replay", "--profile", "gemini",
                            "--workdir", str(tmp_path)])
    assert r.exit_code != 0


def test_wizard_keeps_saved_profile_when_keys_unchanged_and_satisfiable():
    _setup(f"{GROQ}\n{GEM}\n\n")
    text = _keys_file().read_text().replace("groq+gemini", "mix")
    _keys_file().write_text(text)
    _setup("\n\n\n")
    assert _saved()["KEYSTONE_PROFILE"] == "mix"
    _setup(f"{GROQ2}\n\n\n")  # keys changed: recomputed
    assert _saved()["KEYSTONE_PROFILE"] == "groq+gemini"


def test_wizard_drops_unsatisfiable_saved_profile():
    _setup(f"{GROQ}\n\n\n")
    _keys_file().write_text(_keys_file().read_text().replace("=groq\n", "=mix\n"))
    _setup("\n\n\n")
    assert _saved()["KEYSTONE_PROFILE"] == "groq"


def test_tty_branch_uses_getpass_and_never_echoes(monkeypatch):
    import getpass
    answers = iter([GROQ, ""])
    monkeypatch.setattr(ks, "_tty", lambda: True)
    monkeypatch.setattr(getpass, "getpass", lambda prompt="": next(answers))
    r = runner.invoke(app, ["setup"], input="\n")  # the connectors question reads stdin
    assert r.exit_code == 0, r.output
    assert _saved()[ks.GROQ] == GROQ
    assert GROQ not in r.output


def test_start_scripts_skip_setup_only_with_done_marker_and_quote_job():
    sh = (REPO / "start.sh").read_text()
    ps = (REPO / "start.ps1").read_text()
    assert "KEYSTONE_SETUP_DONE=1" in sh and "KEYSTONE_SETUP_DONE=1" in ps
    assert "('  uv run keystone job \"Chase every late submittal\"'" in ps


def test_start_script_polish():
    assert "|| true" in (REPO / "start.sh").read_text()
    ps = (REPO / "start.ps1").read_text()
    assert "$profile" not in ps and "$prof " in ps and "-LiteralPath" in ps
    assert " -Path " not in ps


def test_setup_never_overwrites_an_unreadable_keys_file():
    ks.KEYS_DIR.mkdir(parents=True)
    raw = b"GROQ_API_KEYS=gsk_FAKE\nSLACK_BOT_TOKEN=xoxb-FAKE\n# caf\xe9\n"
    _keys_file().write_bytes(raw)
    res = _setup("\n\n\n")
    assert res.exit_code == 2
    assert str(_keys_file()) in res.output and "gsk_FAKE" not in res.output
    assert _keys_file().read_bytes() == raw
