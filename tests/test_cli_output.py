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
    "cycle-time",
    "throughput",
    "aging",
    "rework",
    "status-time",
    "issues",
    "forecast",
    "growth",
    "fields",
    "config",
]
METRIC_COMMANDS = ["cycle-time", "throughput", "aging", "rework", "status-time", "issues"]


def json_output(result):
    assert result.exit_code == 0, result.output
    return json.loads(result.stdout)


@pytest.mark.parametrize("command", ALL_COMMANDS)
def test_every_command_takes_format_and_the_json_short_form(cli, command):
    result = cli(command, "--help")

    assert "--format" in result.stdout
    assert "--json" in result.stdout
    assert "--csv" not in result.stdout


@pytest.mark.parametrize("command", [*METRIC_COMMANDS, "growth", "fields"])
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
        "--where",
        "--filter",
        "--group-by",
        *(() if command == "aging" else ("--since", "--until", "--by")),
    ]:
        assert option in result.stdout


def test_aging_offers_no_window_options_because_it_has_no_window(cli):
    result = cli("aging", "--help")

    assert not any(option in result.stdout for option in ("--since", "--until", "--by "))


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
    config.save_profile(golden_profile("other"), config.config_path())
    build_store(config.store_path("other"), golden_issues()[:1]).close()

    default = json_output(cli("issues", "--json"))
    from_env = json_output(cli("issues", "--json", env={"JIRASTAT_PROFILE": "other"}))
    from_flag = json_output(
        cli("issues", "--json", "--profile", "team", env={"JIRASTAT_PROFILE": "other"})
    )

    assert (default["meta"]["profile"], len(default["data"])) == ("team", 10)
    assert (from_env["meta"]["profile"], len(from_env["data"])) == ("other", 1)
    assert from_flag["meta"]["profile"] == "team"


def test_an_unknown_profile_names_the_command_that_creates_it(cli, golden_env):
    result = cli("issues", "--profile", "other")

    assert result.exit_code == 1
    assert result.stderr.startswith("error: unknown profile 'other'")
    assert "run `jirastat init --profile other`" in result.stderr


def test_an_incomplete_profile_names_the_command_that_completes_it(cli, golden_env):
    path = config.config_path()
    path.write_text(re.sub(r"^jql = .*\n", "", path.read_text(), flags=re.M))

    result = cli("issues")

    assert result.exit_code == 1
    assert result.stderr == (
        "error: profile 'team' is missing jql; run `jirastat init --profile team`\n"
    )


def test_missing_store_asks_for_a_sync(cli):
    config.save_profile(golden_profile("empty"), config.config_path())

    result = cli("issues")

    assert result.exit_code == 1
    assert "jirastat sync" in result.stderr


def test_commands_rederive_when_stage_overrides_change(cli, golden_env):
    before = json_output(cli("issues", "--json", "--where", "back_transitions > 0"))
    config.save_profile(golden_profile(stages={}), config.config_path())
    after = json_output(cli("issues", "--json", "--where", "back_transitions > 0"))

    assert [r["key"] for r in before["data"]] == ["ABC-4", "ABC-5"]
    assert [r["key"] for r in after["data"]] == ["ABC-4"]


def test_help_command_shows_the_overview_each_command_and_the_topics(cli):
    overview = cli("help")
    assert overview.exit_code == 0
    assert "status-time" in overview.stdout and "jirastat help stages" in overview.stdout

    cycle = cli("help", "cycle-time")
    assert cycle.exit_code == 0 and "--group-by" in cycle.stdout

    assert "queue" in cli("help", "stages").stdout
    assert "flow_efficiency" in cli("help", "metrics").stdout

    unknown = cli("help", "nope")
    assert unknown.exit_code == 1
    assert "jirastat help" in unknown.stderr


TERMS = "Terms: jirastat help stages · metrics"
TABLE_COMMANDS = [
    ["cycle-time"],
    ["cycle-time", "--group-by", "label"],
    ["throughput"],
    ["throughput", "--group-by", "type"],
    ["aging"],
    ["aging", "--group-by", "label"],
    ["rework"],
    ["rework", "--group-by", "type"],
    ["status-time"],
    ["status-time", "--group-by", "type"],
    ["issues"],
    ["issues", "--group-by", "label"],
    ["forecast"],
    ["forecast", "--items", "3", "--start", "2025-04-07", "--deadline", "2025-06-05"],
    ["forecast", "--epic", "ABC-100", "--items", "3", "--deadline", "2025-06-05", "--growth"],
    ["forecast", "--items", "39", "--deadline", "2025-06-05", "--growth"],
    ["forecast", "--items", "1", "--growth", "--where", 'status != "To Do"'],
    ["growth"],
    ["growth", "--since", "2025-02-01", "--until", "2025-03-15"],
    ["fields"],
]


def table_lines(cli, *args, columns=200):
    result = cli(*args, env={"COLUMNS": str(columns)})
    assert result.exit_code == 0, result.output
    return result.stdout.splitlines()


def cells(lines, first):
    return next(line.split() for line in lines if line.split()[:1] == [first])


@pytest.mark.parametrize("columns", [60, 80])
@pytest.mark.parametrize("command", TABLE_COMMANDS, ids=" ".join)
def test_tables_fit_60_and_80_columns_without_cutting_numbers_keys_or_headers(
    cli, golden_env, command, columns
):
    lines = table_lines(cli, *command, columns=columns)
    data = json_output(cli(*command, "--json"))["data"]
    title = lines[0]

    assert max(len(line) for line in lines if line != title) <= columns
    assert not re.search(r"[\d.]…", "\n".join(lines))
    header = lines[next(i for i, line in enumerate(lines) if line.strip().startswith("─")) - 1]
    assert "…" not in header
    for row in data:
        if "key" in row:
            line = next(line for line in lines if f" {row['key']} " in f" {line} ")
            assert row["status"] in line
    for note in json_output(cli(*command, "--json"))["meta"].get("notes", []):
        assert note in lines


def test_the_aging_reference_note_fits_80_columns_with_large_numbers():
    from jirastat.metrics.aging import reference_note

    assert len(reference_note({"p50": 999.9, "p85": 9999.9, "samples": 99999})) <= 80


@pytest.mark.parametrize(
    ("command", "title"),
    [
        (["cycle-time"], "Cycle time (calendar days, resolved 2025-01-01 → 2025-04-01)"),
        (
            ["throughput", "--group-by", "month"],
            "Throughput (issues per month, resolved 2025-01-01 → 2025-03-31)",
        ),
        (["aging"], "Aging (calendar days since first active)"),
        (["rework", "--by", "created"], "Reworked issues (created 2025-01-01 → 2025-04-01)"),
        (["status-time"], "Time in status (calendar days, resolved 2025-01-01 → 2025-04-01)"),
        (["issues"], "Issues (calendar days)"),
        (["issues", "--since", "2025-03-15"], "Issues (calendar days, resolved since 2025-03-15)"),
        (
            ["forecast", "--items", "3"],
            "Forecast (weeks, 3 items, resolved 2025-01-06 → 2025-03-30)",
        ),
        (["growth"], "Scope growth (issues, since work started)"),
        (
            ["growth", "--since", "2025-02-01", "--until", "2025-03-15"],
            "Scope growth (issues, since 2025-02-01 through 2025-03-15)",
        ),
    ],
)
def test_each_table_has_a_title_naming_what_the_unit_and_the_window(
    cli, golden_env, command, title
):
    assert table_lines(cli, *command)[0] == title


def test_cells_hold_numbers_at_one_decimal_without_unit_suffixes(cli, golden_env):
    lines = table_lines(cli, "cycle-time")

    assert cells(lines, "metric") == ["metric", "n", "mean", "p50", "p85", "p95", "unit"]
    assert cells(lines, "wait") == ["wait", "4", "4.8", "4.5", "6.1", "6.7", "days"]
    assert cells(lines, "flow_efficiency") == [
        "flow_efficiency",
        "4",
        "54.9",
        "58.3",
        "66.7",
        "66.7",
        "%",
    ]


def test_ratio_columns_show_percent_in_the_table_and_fractions_in_json(cli, golden_env):
    lines = table_lines(cli, "status-time")
    data = json_output(cli("status-time", "--json"))["data"]

    assert cells(lines, "status") == [
        "status",
        "stage",
        "issues",
        "median",
        "p85",
        "total",
        "share%",
    ]
    assert cells(lines, "In")[-1] == "44.2"
    assert data[0]["share"] == pytest.approx(23 / 52)


def test_tables_use_short_headers_and_csv_the_field_names(cli, golden_env):
    lines = table_lines(cli, "issues")
    csv_header = cli("issues", "--format", "csv").stdout.splitlines()[0]

    assert cells(lines, "key") == [
        "key",
        "summary",
        "type",
        "status",
        "stage",
        "created",
        "resolved",
        "cycle",
        "lead",
        "wait",
        "active",
        "flow",
        "eff%",
        "age",
        "reopens",
        "back-transitions",
    ]
    assert csv_header == (
        "key,summary,type,status,stage,created,resolved,cycle_time,lead_time,wait_time,"
        "active_time,flow_efficiency,age,reopens,back_transitions"
    )


def test_missing_values_print_as_a_dash(cli, golden_env):
    abc7 = cells(table_lines(cli, "issues"), "ABC-7")

    assert abc7[-10:] == ["2025-03-20", "-", "-", "-", "-", "-", "-", "-", "0", "0"]


def test_single_row_summaries_print_as_key_value_tables(cli, golden_env):
    rework = [line.split() for line in table_lines(cli, "rework")]
    throughput = [line.split() for line in table_lines(cli, "throughput")]
    by_type = [line.split() for line in table_lines(cli, "rework", "--group-by", "type")]

    assert ["key", "value"] in rework
    assert ["share%", "60.0"] in rework and ["back-transitions", "2"] in rework
    assert ["weeks", "12"] in throughput and ["total", "5"] in throughput
    assert ["type", "issues", "reworked", "share%", "reopens", "back-transitions"] in by_type
    assert ["Story", "3", "2", "66.7", "0", "2"] in by_type


def test_columns_that_do_not_fit_are_dropped_with_a_note(cli, golden_env):
    narrow = "\n".join(table_lines(cli, "issues", columns=80))
    wide = "\n".join(table_lines(cli, "issues", columns=200))

    assert "7 more columns in a wider terminal or with --format csv" in narrow
    assert "back-transitions" not in narrow
    assert "back-transitions" in wide and "more column" not in wide


@pytest.mark.parametrize("command", METRIC_COMMANDS)
def test_metric_tables_end_with_pointers_to_their_help_and_the_glossary(cli, golden_env, command):
    csv_result = cli(command, "--format", "csv")

    assert table_lines(cli, command)[-3:] == ["", f"How to use: jirastat {command} help", TERMS]
    assert "jirastat help" not in cli(command, "--json").stdout
    assert "jirastat help" not in csv_result.stdout + csv_result.stderr


def test_statistics_tables_explain_their_abbreviations_under_the_notes(cli, golden_env):
    lines = table_lines(cli, "cycle-time")

    assert lines[-6:-3] == [
        "1 resolved issue left out: never entered an active stage",
        "pXX  XX% of issues took at most this long",
        "n    issues counted",
    ]


def test_tables_carry_no_color_codes_when_piped(cli, golden_env):
    assert "\x1b[" not in cli("cycle-time").stdout


def test_a_numeric_column_with_only_missing_values_stays_right_aligned(cli, golden_env):
    lines = table_lines(cli, "issues", "--where", "age > 0d")
    rows = json_output(cli("issues", "--where", "age > 0d", "--json"))["data"]
    assert rows and all(row["cycle_time"] is None for row in rows)
    header = next(line for line in lines if " cycle " in line)
    end = header.index(" cycle ") + len(" cycle")
    row = next(line for line in lines if f" {rows[0]['key']} " in line)
    assert row[end - 1] == "-"


FORECAST = ["forecast", "--items", "3", "--start", "2025-04-07", "--deadline", "2025-06-02"]


def test_forecast_lists_chance_weeks_finish_and_items_by_the_deadline(cli, golden_env):
    lines = table_lines(cli, *FORECAST)
    data = json_output(cli(*FORECAST, "--json"))["data"]

    assert cells(lines, "chance%") == ["chance%", "weeks", "finish", "by", "deadline"]
    assert cells(lines, "85.0")[0] == "85.0"
    assert [row["chance"] for row in data] == [0.5, 0.7, 0.85, 0.95]
    text = "\n".join(lines)
    assert text.count("all done%") == 2  # the summary row and its legend line
    assert sum(line.startswith("chance%  ") for line in lines) == 1


def test_forecast_json_carries_the_history_it_drew_from(cli, golden_env):
    meta = json_output(cli(*FORECAST, "--json"))["meta"]

    assert meta["samples"] == [0, 0, 1, 0, 0, 2, 0, 0, 0, 2, 0, 0]
    assert meta["trials"] == 10_000 and meta["seed"] == 0
    assert meta["history"]["since"].startswith("2025-01-06")


def test_forecast_ends_with_its_legend_and_the_glossary(cli, golden_env):
    lines = table_lines(cli, *FORECAST)

    assert lines[-7] == "assumes no new work joins; --growth replays how it grew"
    assert lines[-6].startswith("chance%  ")
    assert lines[-3:] == [
        "",
        "How to use: jirastat forecast help",
        "Terms: jirastat help forecast · metrics",
    ]


def test_forecast_puts_the_headline_between_the_title_and_the_table(cli, golden_env):
    lines = table_lines(cli, *FORECAST)
    headline = json_output(cli(*FORECAST, "--json"))["meta"]["headline"]

    assert lines[0].startswith("Forecast (")
    assert lines[1 : 1 + len(headline)] == headline


def test_the_forecast_verdict_is_bold_and_never_a_traffic_light_color(cli, golden_env):
    colored = cli(*FORECAST, env={"COLUMNS": "200", "FORCE_COLOR": "1"}).stdout
    plain = cli(*FORECAST, env={"COLUMNS": "200", "NO_COLOR": "1"}).stdout

    assert re.search(r"\x1b\[1m(On track|At risk|Off track)\x1b\[0m for ", colored)
    assert not re.search(r"\x1b\[[\d;]*3[123]m", colored)  # no red, green or yellow
    assert "\x1b[" not in plain


def test_forecast_csv_prints_the_headline_on_stderr(cli, golden_env):
    result = cli(*FORECAST, "--format", "csv")

    assert "chance of all 3 items" in result.stderr
    assert "chance of all" not in result.stdout


def test_forecast_explains_the_deadline_columns_only_when_there_is_a_deadline(cli, golden_env):
    lines = table_lines(cli, "forecast", "--items", "3")

    assert lines[-4].startswith("chance%  ")
    assert not any(line.startswith(("by deadline  ", "all done%  ")) for line in lines)


def test_forecast_growth_shows_what_joined_a_week_in_its_inputs(cli, golden_env):
    # ABC-100 finishes in most futures, so the full layout stays.
    args = ("forecast", "--items", "2", "--epic", "ABC-100", "--growth")
    lines = table_lines(cli, *args)
    summary = json_output(cli(*args, "--json"))["meta"]["summary"]
    without = "\n".join(table_lines(cli, "forecast", "--items", "3"))

    assert cells(lines, "joined/week") == ["joined/week", "0.2"]
    assert cells(lines, "finishes%") == ["finishes%", f"{summary[0]['finishes'] * 100:.1f}"]
    assert cells(lines, "year") == ["year", "pace", f"{summary[0]['year_pace']:.1f}"]
    assert "growth: 0 to 1 joined a week, mean 0.2" in lines
    assert "finishes%    futures that finish within 10 years" in lines
    assert "year pace    done a week to finish in about a year" in lines
    for term in ("joined/week", "finishes%", "year pace"):
        assert term not in without


def test_forecast_growth_with_a_status_filter_says_when_an_issue_joins(cli, golden_env):
    note = "new work: an issue joins when its status starts to match"
    by_status = ("forecast", "--growth", "--where", 'status != "To Do"')
    full = table_lines(cli, *by_status, "--items", "1")
    brief = table_lines(cli, *by_status)
    by_type = table_lines(cli, "forecast", "--items", "1", "--growth", "--where", "type != Bug")

    assert full[full.index(note) - 1] == "growth: 0 to 2 joined a week, mean 0.7"
    assert brief[brief.index(note) - 1] == "closed 0 to 2 a week, new work 0 to 2 a week"
    assert note not in by_type


def test_forecast_that_never_finishes_prints_only_its_answer(cli, golden_env):
    lines = table_lines(cli, "forecast", "--items", "39", "--growth")
    with_deadline = table_lines(
        cli, "forecast", "--items", "39", "--deadline", "2025-06-05", "--growth"
    )

    assert "39 items: not done at this pace" in lines
    assert not any(line.split()[:1] == ["chance%"] for line in lines)
    assert "Inputs" not in lines
    assert not any(line.startswith(("joined/week", "year pace", "history:")) for line in lines)
    assert lines[lines.index("39 items: not done at this pace") + 3 :] == [
        "",
        "closed 0 to 2 a week, new work 0 to 2 a week",
        "",
        "How to use: jirastat forecast help",
        "Terms: jirastat help forecast · metrics",
    ]
    # The deadline table keeps only the columns with numbers, and the legend explains them.
    assert cells(with_deadline, "chance%") == ["chance%", "by", "deadline"]
    assert "Inputs" not in with_deadline
    assert any(line.startswith("by deadline  ") for line in with_deadline)
    assert not any(
        line.startswith(("all done%", "joined/week", "history:")) for line in with_deadline
    )
    assert "closed 0 to 2 a week, new work 0 to 2 a week" in with_deadline


def test_legend_leaves_out_the_columns_a_narrow_table_dropped(cli, golden_env):
    wide = table_lines(cli, "growth")
    narrow = table_lines(cli, "growth", columns=40)
    header = next(line for line in narrow if line.split()[:1] == ["epic"])

    assert "net/week" not in header
    assert any(line.startswith("net/week  ") for line in wide)
    assert not any(line.startswith("net/week  ") for line in narrow)
    assert any(line.startswith("at start  ") for line in narrow)


def test_forecast_help_offers_growth(cli):
    text = cli("forecast", "--help", env={"COLUMNS": "80"}).stdout

    assert "--growth" in text
    assert "jirastat forecast --epic ABC-100 --growth" in text


def test_forecast_rejects_a_date_it_cannot_read(cli, golden_env):
    result = cli("forecast", "--deadline", "next friday")

    assert result.exit_code == 1
    assert result.stderr == "error: --deadline 'next friday': use a date such as 2027-01-11\n"


def test_forecast_explained_in_the_metrics_topic(cli):
    assert "forecast" in cli("help", "metrics").stdout


def test_messages_start_with_a_colored_prefix_and_stay_plain_without_color(cli, golden_env):
    colored = cli("cycle-time", "--group-by", "nope", env={"FORCE_COLOR": "1"})
    plain = cli("cycle-time", "--group-by", "nope", env={"NO_COLOR": "1"})

    assert colored.exit_code == plain.exit_code == 1
    assert colored.stderr.startswith("\x1b[1;31merror:\x1b[0m ")
    assert plain.stderr.startswith("error: --group-by 'nope': choose one of type, epic")
    assert "\x1b[" not in plain.stderr


@pytest.mark.parametrize("command", TABLE_COMMANDS, ids=" ".join)
def test_notes_legends_and_headlines_fit_60_columns(cli, golden_env, command):
    meta = json_output(cli(*command, "--json"))["meta"]
    lines = table_lines(cli, *command, columns=60)
    written = [*meta.get("notes", []), *meta.get("headline", [])]
    legend_start = next((i for i, line in enumerate(lines) if line.startswith("How to use")), None)

    assert all(len(line) <= 60 for line in written)
    if legend_start is not None:
        assert all(len(line) <= 60 for line in lines[legend_start - 4 :])


@pytest.mark.parametrize("topic", ["stages", "metrics", "forecast"])
def test_help_topics_fit_60_columns_with_bold_terms_and_a_see_also(cli, topic):
    result = cli("help", topic, env={"COLUMNS": "60"})
    colored = cli("help", topic, env={"COLUMNS": "60", "FORCE_COLOR": "1"}).stdout

    assert result.exit_code == 0
    assert all(len(line) <= 60 for line in result.stdout.splitlines())
    assert "See also" in result.stdout
    assert "\x1b[1m" in colored and "\x1b[1;36mjirastat help" in colored
    assert len(result.stdout.splitlines()) <= 50


def test_help_topics_keep_config_section_names(cli):
    assert "[profiles.NAME.stages]" in cli("help", "stages").stdout


HELP_COMMANDS = [*ALL_COMMANDS]


@pytest.mark.parametrize("command", HELP_COMMANDS)
def test_command_help_works_in_both_orders_and_shows_examples(cli, command):
    after = cli(command, "help")
    flag = cli(command, "--help")

    assert after.exit_code == flag.exit_code == 0
    assert after.stdout == flag.stdout
    assert "Examples" in flag.stdout
    assert f"jirastat {command}" in flag.stdout


def test_cycle_still_runs_cycle_time_but_the_overview_lists_only_cycle_time(cli, golden_env):
    overview = cli("--help", env={"COLUMNS": "80"}).stdout
    names = [line.split()[0] for line in overview.splitlines() if line.startswith("  ")]

    assert json_output(cli("cycle", "--json")) == json_output(cli("cycle-time", "--json"))
    assert "cycle-time" in names and "cycle" not in names


def test_the_overview_lists_every_command_with_its_whole_summary(cli):
    from jirastat.cli import app

    overview = " ".join(cli("--help", env={"COLUMNS": "80"}).stdout.split())
    commands = {c.name or c.callback.__name__.replace("_", "-"): c for c in app.registered_commands}

    for name in [*ALL_COMMANDS, "help"]:
        short = commands[name].short_help
        assert short and len(short.split()) <= 7, name
        assert short in overview, name


def help_in_a_terminal(*args, columns):
    """Help as a real terminal of this width prints it. Typer's test runner forces help to
    80 columns, so this runs jirastat in a subprocess."""
    import os
    import subprocess
    import sys

    code = "import sys; from jirastat.cli import app; sys.argv[0] = 'jirastat'; app()"
    env = {**os.environ, "COLUMNS": str(columns), "NO_COLOR": "1"}
    result = subprocess.run(
        [sys.executable, "-c", code, *args], env=env, capture_output=True, text=True
    )
    return result.stdout


def test_help_is_boxed_in_a_wide_terminal_and_plain_in_a_narrow_one():
    wide = help_in_a_terminal("cycle-time", "--help", columns=120)
    narrow = help_in_a_terminal("cycle-time", "--help", columns=60)

    assert "╭" in wide
    assert "╭" not in narrow
    assert max(len(line) for line in narrow.splitlines()) <= 60


def test_every_help_page_fits_60_columns():
    """In one subprocess, since each start-up costs more than the help it prints."""
    import os
    import subprocess
    import sys

    code = (
        "import sys\nfrom jirastat.cli import app\nfor name in sys.argv[1:]:\n"
        "    print('\\f' + name)\n    try:\n        app([name, '--help'], prog_name='jirastat')\n"
        "    except SystemExit:\n        pass\n"
    )
    commands = [*ALL_COMMANDS, "help"]
    env = {**os.environ, "COLUMNS": "60", "NO_COLOR": "1"}
    result = subprocess.run(
        [sys.executable, "-c", code, *commands], env=env, capture_output=True, text=True
    )
    pages = dict(page.split("\n", 1) for page in result.stdout.split("\f")[1:])

    assert list(pages) == commands
    for name, page in pages.items():
        assert "Examples" in page, name
        assert [line for line in page.splitlines() if len(line) > 60] == [], name


def test_options_name_a_placeholder_and_their_default():
    text = " ".join(help_in_a_terminal("cycle-time", "--help", columns=60).split())

    for placeholder in ["--profile NAME", "--since WHEN", "--until WHEN", "--where EXPR"]:
        assert placeholder in text
    assert "default: 90 days before --until" in text
    assert "default: resolved" in text


@pytest.mark.parametrize("command", ["cycle-time", "forecast", "growth"])
def test_a_since_before_the_synced_data_warns(cli, golden_env, command):
    result = cli(command, "--since", "2024-06-01", "--format", "json")

    assert result.exit_code == 0, result.output
    assert "warning: --since 2024-06-01 is before the synced data, which starts 2024-09-01" in (
        result.stderr
    )
    assert "warning" not in cli(command, "--format", "json").stderr


def test_the_title_shows_the_last_day_an_until_date_counts(cli, golden_env):
    result = cli("issues", "--since", "2025-02-01", "--until", "2025-02-11")

    assert "resolved 2025-02-01 → 2025-02-11" in result.stdout


def test_forecast_help_draws_the_history_and_the_future_around_today(cli):
    text = cli("forecast", "--help", env={"COLUMNS": "80"}).stdout

    assert "--since ······· --until   │   --start ······ --deadline" in text
    assert "the weeks it learns from  │   the weeks it plays out" in text


def test_a_title_too_wide_for_the_terminal_wraps_at_its_parenthesis(cli, golden_env):
    narrow = table_lines(cli, "throughput", columns=56)
    wide = table_lines(cli, "throughput")

    assert narrow[:2] == ["Throughput", "(issues per week, resolved 2025-01-06 → 2025-03-30)"]
    assert wide[0] == "Throughput (issues per week, resolved 2025-01-06 → 2025-03-30)"


def test_a_since_before_the_synced_data_titles_the_window_from_the_data(cli, golden_env):
    result = cli("cycle-time", "--since", "2024-06-01")

    assert result.stdout.splitlines()[0] == (
        "Cycle time (calendar days, resolved 2024-09-01 → 2025-04-01)"
    )


@pytest.mark.parametrize("command", ["cycle-time", "forecast", "growth"])
def test_a_type_no_issue_has_names_the_types_there_are(cli, golden_env, command):
    result = cli(command, "--type", "Bgu")

    assert result.exit_code == 1
    assert "no synced issue has type Bgu; the types are Bug, Story, Task" in result.stderr
    assert cli(command, "--type", "bug").exit_code == 0


def test_fields_lists_the_values_a_text_field_has(cli, golden_env):
    lines = table_lines(cli, "fields", "type")
    data = json_output(cli("fields", "type", "--json"))["data"]

    assert lines[0] == "Values of type"
    assert {row["value"] for row in data} == {"Bug", "Story", "Task"}
    assert sum(row["issues"] for row in data) == len(json_output(cli("issues", "--json"))["data"])
    assert any(line.startswith("issues  synced issues with this value") for line in lines)


def test_fields_refuses_a_field_without_a_list_of_values(cli, golden_env):
    result = cli("fields", "cycle_time")

    assert result.exit_code == 1
    assert "'cycle_time' is not a text field; pick one of type, status, labels" in result.stderr


def test_fields_help_still_shows_help(cli):
    result = cli("fields", "help")

    assert result.exit_code == 0
    assert "jirastat fields type" in result.stdout
