import json

import pytest
import respx
from keyring.errors import KeyringError

from jirastat import config
from jirastat.filters.fields import FIELDS

from fixtures import API, SITE, FakeJira, golden_issues, golden_profile

ANSWERS = f"{SITE}\nyou@example.com\nsecret-token\ny\nproject = ABC\n"


@pytest.fixture
def jira():
    fake = FakeJira(golden_issues())
    with respx.mock(assert_all_called=False) as router:
        fake.install(router)
        yield router


def test_init_writes_the_profile_and_never_the_token(cli, jira, memory_keyring):
    result = cli("init", "--profile", "team", input=ANSWERS)

    assert result.exit_code == 0, result.output
    profile = config.load_profile(None, config.config_path())
    assert (profile.name, profile.site, profile.email, profile.jql) == (
        "team",
        SITE,
        "you@example.com",
        "project = ABC",
    )
    assert profile.fields == {"team": "customfield_team", "epic_link": "customfield_epic"}
    assert profile.changelog_source == "bulk"
    assert "secret-token" not in config.config_path().read_text()
    assert memory_keyring.get_password("jirastat", "you@example.com") == "secret-token"


NO_PROMPTS = (
    "--site",
    SITE,
    "--email",
    "you@example.com",
    "--jql",
    "project = ABC",
    "--no-save-token",
)


def test_init_prints_each_status_with_its_default_stage(cli, jira):
    result = cli("init", "--json", *NO_PROMPTS, env={"JIRASTAT_API_TOKEN": "env-token"})

    assert result.exit_code == 0, result.output
    rows = json.loads(result.stdout)["data"]
    assert {r["status"]: r["stage"] for r in rows} == {
        "To Do": "queue",
        "In Progress": "active",
        "Blocked": "active",
        "Done": "done",
        "Closed": "done",
    }


def test_init_rejects_bad_credentials_and_writes_nothing(cli, jira):
    jira.get(f"{API}/myself").respond(401, json={"errorMessages": ["unauthorized"]})

    result = cli("init", input=ANSWERS)

    assert result.exit_code == 1
    assert "rejected" in result.stderr
    assert not config.config_path().exists()


def test_init_can_skip_the_keyring(cli, jira, memory_keyring):
    answers = f"{SITE}\nyou@example.com\nsecret-token\nn\nproject = ABC\n"

    result = cli("init", input=answers)

    assert result.exit_code == 0, result.output
    assert memory_keyring.passwords == {}
    assert "JIRASTAT_API_TOKEN" in result.stdout


def test_init_keeps_the_profile_when_the_keyring_refuses_the_token(cli, jira, memory_keyring):
    def refuse(service, username, password):
        raise KeyringError("Can't store password on keychain")

    memory_keyring.set_password = refuse

    result = cli("init", "--profile", "team", input=ANSWERS)

    assert result.exit_code == 0, result.output
    assert config.load_profile(None, config.config_path()).jql == "project = ABC"
    assert "warning: could not save the token to the keyring" in result.stderr
    assert "set JIRASTAT_API_TOKEN instead" in result.stderr
    assert "could not save" not in result.stdout


def test_init_takes_options_and_the_env_token_without_prompting(cli, jira):
    result = cli("init", *NO_PROMPTS, env={"JIRASTAT_API_TOKEN": "env-token"})

    assert result.exit_code == 0, result.output
    assert config.load_profile(None, config.config_path()).jql == "project = ABC"
    assert "env-token" not in config.config_path().read_text()


def test_init_writes_the_config_file_that_config_names_and_the_store_db_names(cli, jira, tmp_path):
    config_file, db = tmp_path / "elsewhere" / "jirastat.toml", tmp_path / "issues.duckdb"
    args = ("--config", str(config_file), "--db", str(db), "init", "--json", *NO_PROMPTS)

    result = cli(*args, env={"JIRASTAT_API_TOKEN": "env-token"})

    assert result.exit_code == 0, result.output
    assert config.load_profile(None, config_file).jql == "project = ABC"
    assert not config.config_path().exists()
    notes = json.loads(result.stdout)["meta"]["notes"]
    assert notes[0] == f"profile 'default' written to {config_file}"
    assert f"`jirastat sync` fetches the issues into {db}" in notes


def test_init_keeps_the_first_profile_as_default_and_existing_overrides(cli, jira):
    config.save_profile(
        golden_profile("team", filters={"clean": "reopens = 0"}), config.config_path()
    )

    first = cli("init", "--profile", "other", input=ANSWERS)
    again = cli("init", "--profile", "team", input=ANSWERS)

    assert first.exit_code == 0 and again.exit_code == 0
    assert config.load_profile(None, config.config_path()).name == "team"
    team = config.load_profile("team", config.config_path())
    assert team.stages == {"blocked": "queue"}
    assert team.filters == {"clean": "reopens = 0"}


def test_fields_lists_the_registry(cli):
    result = cli("fields", "--json")

    rows = json.loads(result.stdout)["data"]
    assert [r["name"] for r in rows] == list(FIELDS)
    assert {r["name"]: r["kind"] for r in rows}["cycle_time"] == "derived"
    assert set(rows[0]) == {"name", "kind", "type", "description"}
