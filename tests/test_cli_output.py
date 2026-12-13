import csv
import io
import json
import re

import pytest

from jirastat import config
from jirastat.filters.fields import FIELDS

from fixtures import build_store, golden_issues, golden_profile

ALL_COMMANDS = [
    "init",
    "sync",
    "cycle",
    "throughput",
    "aging",
    "rework",
    "status-time",
    "issues",
    "fields",
]
METRIC_COMMANDS = ["cycle", "throughput", "aging", "rework", "status-time", "issues"]


def json_output(result):
    assert result.exit_code == 0, result.output
    return json.loads(result.stdout)


@pytest.mark.parametrize("command", ALL_COMMANDS)
def test_every_command_takes_format_and_the_json_short_form(cli, command):
    result = cli(command, "--help")

    assert "--format" in result.stdout
    assert "--json" in result.stdout
    assert "--csv" not in result.stdout


@pytest.mark.parametrize("command", [*METRIC_COMMANDS, "fields"])
def test_json_flag_matches_format_json(cli, golden_env, command):
    assert json_output(cli(command, "--json")) == json_output(cli(command, "--format", "json"))


def test_json_flag_refuses_a_conflicting_format(cli, golden_env):
    result = cli("issues", "--json", "--format", "csv")

    assert result.exit_code == 1
    assert "error: --json and --format csv disagree; pick one" in result.stderr


@pytest.mark.parametrize("command", METRIC_COMMANDS)
def test_metric_commands_share_the_filter_options(cli, command):
    result = cli(command, "--help")

    for option in [
        "--profile",
        "--type",
        "--label",
        "--exclude-label",
        "--epic",
        "--assignee",
        "--since",
        "--until",
        "--by",
        "--where",
        "--filter",
        "--group-by",
    ]:
        assert option in result.stdout


def test_table_is_the_default(cli, golden_env):
    result = cli("issues", "--type", "Bug")

    assert result.exit_code == 0, result.output
    assert "ABC-3" in result.stdout
    assert "ABC-6" in result.stdout
    assert "cycle" in result.stdout
    assert "ABC-2" not in result.stdout


def test_json_has_meta_and_data(cli, golden_env):
    payload = json_output(cli("issues", "--json", "--type", "Bug"))

    assert set(payload) == {"meta", "data"}
    meta = payload["meta"]
    assert meta["profile"] == "team"
    assert meta["filter"] == "type = Bug"
    assert meta["group_by"] is None
    assert meta["counts"]["issues"] == 2
    assert {"window", "by", "notes"} <= set(meta)
    abc3 = next(row for row in payload["data"] if row["key"] == "ABC-3")
    assert abc3["resolved"] == "2025-02-12T00:00:00+00:00"
    assert abc3["cycle_time"] == 9


def test_csv_prints_rows_only_with_notes_on_stderr(cli, golden_env):
    result = cli("issues", "--format", "csv", "--group-by", "label")

    assert result.exit_code == 0, result.output
    rows = list(csv.DictReader(io.StringIO(result.stdout)))
    assert rows[0]["label"]
    assert {r["key"] for r in rows if r["label"] == "frontend"} == {"ABC-4", "ABC-5", "ABC-6"}
    assert "more than one label group" in result.stderr
    assert "more than one label group" not in result.stdout


def test_no_grouping_by_default(cli, golden_env):
    payload = json_output(cli("issues", "--json"))

    assert payload["meta"]["group_by"] is None
    assert "assignee" not in payload["data"][0]
    assert "type" in payload["data"][0]
    assert all(set(row) == set(payload["data"][0]) for row in payload["data"])


@pytest.mark.parametrize("group_by", ["type", "epic", "label", "assignee", "week", "month"])
def test_group_by_adds_one_level(cli, golden_env, group_by):
    payload = json_output(cli("issues", "--json", "--group-by", group_by))

    assert payload["meta"]["group_by"] == group_by
    assert all(group_by in row for row in payload["data"])


def test_label_grouping_says_issues_count_in_several_groups(cli, golden_env):
    payload = json_output(cli("issues", "--json", "--group-by", "label"))

    assert payload["meta"]["notes"] == ["1 issue counts in more than one label group"]
    assert sum(1 for row in payload["data"] if row["key"] == "ABC-5") == 2


def test_unknown_group_by_fails(cli, golden_env):
    result = cli("issues", "--group-by", "colour")

    assert result.exit_code == 1
    assert "--group-by" in result.stderr


def test_unknown_where_field_prints_the_field_list(cli, golden_env):
    result = cli("issues", "--where", "colour = red")

    assert result.exit_code == 1
    for name in FIELDS:
        assert name in result.stderr


def test_profile_from_flag_then_env_then_default(cli, golden_env, tmp_path):
    config.save_profile(golden_profile("other"))
    build_store(config.store_path("other"), golden_issues()[:1]).close()

    default = json_output(cli("issues", "--json"))
    from_env = json_output(cli("issues", "--json", env={"JIRASTAT_PROFILE": "other"}))
    from_flag = json_output(
        cli("issues", "--json", "--profile", "team", env={"JIRASTAT_PROFILE": "other"})
    )

    assert (default["meta"]["profile"], len(default["data"])) == ("team", 10)
    assert (from_env["meta"]["profile"], len(from_env["data"])) == ("other", 1)
    assert from_flag["meta"]["profile"] == "team"


def test_missing_store_asks_for_a_sync(cli):
    config.save_profile(golden_profile("empty"))

    result = cli("issues")

    assert result.exit_code == 1
    assert "jirastat sync" in result.stderr


def test_commands_rederive_when_stage_overrides_change(cli, golden_env):
    before = json_output(cli("issues", "--json", "--where", "back_transitions > 0"))
    config.save_profile(golden_profile(stages={}))
    after = json_output(cli("issues", "--json", "--where", "back_transitions > 0"))

    assert [r["key"] for r in before["data"]] == ["ABC-4", "ABC-5"]
    assert [r["key"] for r in after["data"]] == ["ABC-4"]


def test_help_command_shows_the_overview_each_command_and_the_topics(cli):
    overview = cli("help")
    assert overview.exit_code == 0
    assert "status-time" in overview.stdout and "jirastat help stages" in overview.stdout

    cycle = cli("help", "cycle")
    assert cycle.exit_code == 0 and "--group-by" in cycle.stdout

    assert "queue" in cli("help", "stages").stdout
    assert "flow_efficiency" in cli("help", "metrics").stdout

    unknown = cli("help", "nope")
    assert unknown.exit_code == 1
    assert "jirastat help" in unknown.stderr


ALL_TIME = ("--since", "2020-01-01")


def test_single_row_tables_print_one_labeled_metric_per_line(cli, golden_env):
    out = cli("cycle", *ALL_TIME).stdout

    assert "…" not in out
    lines = {line.split("│")[1].strip(): line for line in out.splitlines() if line.count("│") == 3}
    assert "cycle p85" in lines and "flow efficiency p50" in lines
    assert lines["cycle p85"].split("│")[2].strip().endswith("d")
    assert lines["flow efficiency p50"].split("│")[2].strip().endswith("%")


def test_tables_name_the_window(cli, golden_env):
    out = cli("cycle", *ALL_TIME).stdout

    assert "resolved 2020-01-01 → 2025-04-01" in out


def test_multi_row_tables_keep_full_labels_and_round_values(cli, golden_env):
    out = cli("status-time", *ALL_TIME).stdout

    assert "…" not in out
    assert "median" in out and "share" in out
    assert not re.search(r"\d\.\d{3}", out)


def test_only_the_summary_column_shrinks_on_a_narrow_terminal(cli, golden_env):
    out = cli("rework", *ALL_TIME, env={"COLUMNS": "70"}).stdout

    header = next(line for line in out.splitlines() if "key" in line)
    assert "back-transitions" in header and "status" in header
    for line in out.splitlines():
        cells = [c.strip() for c in line.split("│")[1:-1]]
        if cells and cells[0].startswith("ABC-"):
            assert "…" not in cells[0] and "…" not in "".join(cells[2:])
