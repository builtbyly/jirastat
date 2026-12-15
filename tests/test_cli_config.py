import json
import shutil

import pytest

from jirastat import config

from fixtures import SITE

STORE_COMMANDS = [
    ["cycle-time"],
    ["throughput"],
    ["aging"],
    ["rework"],
    ["status-time"],
    ["issues"],
    ["forecast"],
    ["growth"],
    ["fields", "type"],
    ["config"],
]


def rows(result):
    assert result.exit_code == 0, result.output
    return {row["key"]: row["value"] for row in json.loads(result.stdout)["data"]}


@pytest.fixture
def moved(golden_env, tmp_path):
    """The golden config and store moved away from their default paths."""
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    moved = (elsewhere / "jirastat.toml", elsewhere / "issues.duckdb")
    shutil.move(config.config_path(), moved[0])
    shutil.move(config.store_path("team"), moved[1])
    return moved


@pytest.mark.parametrize("command", STORE_COMMANDS, ids=" ".join)
def test_config_and_db_options_and_env_vars_point_every_command_at_other_files(cli, moved, command):
    config_file, db = moved
    flags = cli("--config", str(config_file), "--db", str(db), *command, "--json")
    env = cli(*command, "--json", env={"JIRASTAT_CONFIG": str(config_file), "JIRASTAT_DB": str(db)})

    assert flags.exit_code == 0, flags.output
    assert flags.stdout == env.stdout
    assert cli(*command).exit_code == 1


def test_a_missing_store_names_the_file_it_looked_for(cli, moved):
    config_file, _ = moved
    result = cli("--config", str(config_file), "--db", "/nowhere/x.duckdb", "issues")

    assert result.exit_code == 1
    assert result.stderr == (
        "error: no data for profile 'team' at /nowhere/x.duckdb; run `jirastat sync` first\n"
    )


def test_the_overview_shows_the_global_options_with_their_env_vars(cli):
    text = " ".join(cli("--help", env={"COLUMNS": "80"}).stdout.split())

    assert "--db FILE DuckDB database file. [env var: JIRASTAT_DB; default:" in text
    assert "--config FILE Configuration file. [env var: JIRASTAT_CONFIG; default:" in text


def test_config_shows_the_files_the_profile_and_its_settings(cli, golden_env):
    shown = rows(cli("config", "--json"))

    assert shown == {
        "config_file": str(config.config_path()),
        "database": str(config.store_path("team")),
        "profile": "team, from default_profile",
        "site": SITE,
        "email": "you@example.com",
        "api_token": "not set: set JIRASTAT_API_TOKEN, or save one with `jirastat init`",
        "jql": "project = ABC",
        "changelog_source": "bulk",
        "fields": "none",
        "stages.blocked": "queue",
        "filters": "none",
        "synced": "2025-04-01 00:00 UTC",
    }


def test_config_says_where_the_profile_comes_from(cli, golden_env):
    flag = rows(cli("config", "--json", "--profile", "team"))
    env = rows(cli("config", "--json", env={"JIRASTAT_PROFILE": "team"}))

    assert flag["profile"] == "team, from --profile"
    assert env["profile"] == "team, from JIRASTAT_PROFILE"


def test_config_shows_the_files_the_global_options_name(cli, moved):
    config_file, db = moved
    shown = rows(cli("--config", str(config_file), "--db", str(db), "config", "--json"))

    assert (shown["config_file"], shown["database"]) == (str(config_file), str(db))


def test_config_says_where_the_token_comes_from_and_never_prints_it(
    cli, golden_env, memory_keyring
):
    memory_keyring.set_password("jirastat", "you@example.com", "keyring-secret")
    from_keyring = rows(cli("config", "--json"))
    outputs = [
        cli("config", *args, env={"JIRASTAT_API_TOKEN": "env-secret"})
        for args in ([], ["--json"], ["--format", "csv"])
    ]

    assert from_keyring["api_token"] == "set, from the keyring"
    assert rows(outputs[1])["api_token"] == "set, from JIRASTAT_API_TOKEN"
    for result in outputs:
        assert "secret" not in result.stdout + result.stderr


def test_config_wraps_a_long_value_instead_of_cutting_it(cli, golden_env):
    result = cli("config", env={"COLUMNS": "60"})
    lines = result.stdout.splitlines()
    path = str(config.store_path("team"))

    assert result.exit_code == 0
    assert max(len(line) for line in lines) <= 60
    assert "…" not in result.stdout
    assert path in "".join(line[20:].strip() for line in lines)
