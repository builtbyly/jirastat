from typer.testing import CliRunner

from jirastat.cli import app

COMMANDS = [
    "init",
    "sync",
    "cycle-time",
    "throughput",
    "aging",
    "rework",
    "status-time",
    "issues",
    "growth",
    "fields",
    "config",
]


def test_help_lists_every_command():
    result = CliRunner().invoke(app, ["--help"])

    assert result.exit_code == 0
    for command in COMMANDS:
        assert command in result.stdout
