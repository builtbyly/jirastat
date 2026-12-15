import json
import re

import pytest
import respx

from jirastat import clock, config

from fixtures import FakeJira, at, golden_issues, golden_profile

TOKEN = {"JIRASTAT_API_TOKEN": "token"}


@pytest.fixture
def jira():
    config.save_profile(golden_profile(), config.config_path())
    fake = FakeJira(golden_issues())
    with respx.mock(assert_all_called=False) as router:
        fake.install(router)
        yield fake


def sync_json(cli, *args):
    result = cli("sync", "--json", *args, env=TOKEN)
    assert result.exit_code == 0, result.output
    return json.loads(result.stdout)


def test_sync_reports_counts_and_fills_the_store(cli, jira):
    payload = sync_json(cli)

    assert payload["data"] == [
        {"mode": "full", "fetched": 10, "changelogs": 21, "removed": 0, "total": 10}
    ]
    issues = cli("issues", "--json")
    assert len(json.loads(issues.stdout)["data"]) == 10


def test_sync_fills_the_store_that_db_names(cli, jira, tmp_path):
    db = tmp_path / "issues.duckdb"

    result = cli("--db", str(db), "sync", "--json", env=TOKEN)

    assert result.exit_code == 0, result.output
    assert len(json.loads(cli("--db", str(db), "issues", "--json").stdout)["data"]) == 10
    assert not config.store_path("team").exists()


def test_second_sync_is_incremental_and_reports_removed_issues(cli, jira):
    sync_json(cli)
    jira.set_issues([i for i in golden_issues() if i.key not in ("ABC-1", "ABC-2")])
    jira.changed = set()

    payload = sync_json(cli)

    assert payload["data"][0]["mode"] == "incremental"
    assert payload["data"][0]["removed"] == 2
    assert payload["meta"]["notes"] == ["removed 2 issues no longer in scope"]


def test_full_flag(cli, jira):
    sync_json(cli)

    assert sync_json(cli, "--full")["data"][0]["mode"] == "full"


def test_changelog_source_flag_overrides_the_profile(cli, jira):
    sync_json(cli, "--changelog-source", "per-issue")

    assert jira.per_issue_route.call_count == 10
    assert jira.bulk_route.call_count == 0


def test_unknown_changelog_source_fails(cli, jira):
    result = cli("sync", "--changelog-source", "magic", env=TOKEN)

    assert result.exit_code != 0


def test_bulk_client_error_suggests_per_issue(cli, jira):
    jira.bulk_status = 400

    result = cli("sync", env=TOKEN)

    assert result.exit_code == 1
    assert "--changelog-source per-issue" in result.stderr


def test_sync_without_a_token_explains_where_to_put_one(cli, jira):
    result = cli("sync")

    assert result.exit_code == 1
    assert "JIRASTAT_API_TOKEN" in result.stderr


def summary(cli):
    result = cli("sync", env=TOKEN)
    assert result.exit_code == 0, result.output
    return result.stdout


def test_sync_prints_one_summary_line(cli, jira):
    assert re.fullmatch(r"full sync: 10 issues, 21 changelog entries \(\d+s\)\n", summary(cli))


def test_incremental_sync_line_counts_updated_stored_and_removed(cli, jira):
    summary(cli)
    jira.set_issues([i for i in golden_issues() if i.key not in ("ABC-1", "ABC-2")])
    jira.changed = {"ABC-3"}

    line = summary(cli)

    assert re.fullmatch(r"incremental sync: 1 updated, 8 stored, 2 removed \(\d+s\)\n", line)


def test_sync_with_nothing_changed_says_up_to_date(cli, jira):
    summary(cli)
    jira.changed = set()

    assert re.fullmatch(r"up to date, 10 stored \(\d+s\)\n", summary(cli))


def test_sync_line_reads_minutes_and_seconds_from_a_minute_on(cli, jira, monkeypatch):
    times = iter([at("2025-04-01T10:00:00"), at("2025-04-01T10:01:12")])
    monkeypatch.setattr(clock, "now", lambda: next(times))

    assert summary(cli).endswith(" (1m 12s)\n")


def test_sync_shows_no_progress_when_stderr_is_not_a_terminal(cli, jira):
    result = cli("sync", env=TOKEN)

    assert result.exit_code == 0, result.output
    assert result.stderr == ""
