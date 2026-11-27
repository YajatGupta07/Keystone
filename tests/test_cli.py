from typer.testing import CliRunner

from keystone.cli import app

runner = CliRunner()


def test_cli_help_lists_commands():
    result = runner.invoke(app, ["--help"])
    assert result.exit_code == 0
    for cmd in ("run", "demo", "serve", "bench-models"):
        assert cmd in result.output


def test_stub_commands_print_not_implemented():
    for cmd in ("run", "demo", "serve", "bench-models"):
        result = runner.invoke(app, [cmd])
        assert result.exit_code == 0
        assert "not implemented yet" in result.output
