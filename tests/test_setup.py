import os
import shutil
import stat
import subprocess
from pathlib import Path

from typer.testing import CliRunner

from keystone_agent import setup as ks
from keystone_agent.cli import app

runner = CliRunner()
REPO = Path(__file__).resolve().parents[1]
GROQ = "gsk_" + "a1B2" * 6
GROQ2 = "gsk_" + "z9Y8" * 6
GEM = "AIza" + "Q" * 35


def _keys_file():
    return ks.KEYS_DIR / "keys.env"


def _saved():
    return ks.parse_env(_keys_file().read_text())


def _setup(inp: str, *args: str):
    return runner.invoke(app, ["setup", *args], input=inp)


def test_parse_env_handles_comments_blanks_quotes_export():
    text = "# c\n\nA=1\nexport B = 'two'\nC=\"th ree\"\nbad line\nD=x=y\n  E=5  \n"
    assert ks.parse_env(text) == {"A": "1", "B": "two", "C": "th ree", "D": "x=y", "E": "5"}


def test_load_env_precedence_env_over_dotenv_over_keys(monkeypatch):
    ks.KEYS_DIR.mkdir(parents=True)
    _keys_file().write_text("A=keys\nB=keys\nC=keys\n")
    (ks.DOTENV_DIR / ".env").write_text("A=dot\nB=dot\n")
    env = {"A": "real"}
    ks.load_env(env)
    assert env == {"A": "real", "B": "dot", "C": "keys"}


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
    assert stat.S_IMODE(_keys_file().stat().st_mode) == 0o600
    assert stat.S_IMODE(ks.KEYS_DIR.stat().st_mode) == 0o700
    for secret in (GROQ, GROQ2, GEM):
        assert secret not in r.output
    assert "claude_desktop_config" in r.output and str(REPO) in r.output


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


def test_start_sh_syntax_ok():
    for script in ("start.sh",):
        subprocess.run(["bash", "-n", str(REPO / script)], check=True)
    assert os.access(REPO / "start.sh", os.X_OK)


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
