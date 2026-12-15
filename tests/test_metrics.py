"""Golden tests: every expected number is computed by hand from fixtures.golden_issues()."""

import json
import math
from datetime import timedelta

import pytest

from jirastat.filters.compile import compile_filter
from jirastat.filters.options import build_filter, build_window
from jirastat.metrics import aging, cycle, issues, rework, status_time, throughput

from fixtures import GOLDEN_NOW, at, build_store


@pytest.fixture(scope="module")
def store(tmp_path_factory):
    s = build_store(tmp_path_factory.mktemp("metrics") / "team.duckdb")
    yield s
    s.close()


@pytest.fixture
def run(store):
    def run_metric(metric, *, since=None, until=None, by=None, group_by=None, **filters):
        flt = compile_filter(build_filter(**filters), GOLDEN_NOW)
        window = build_window(since, until, by, GOLDEN_NOW)
        return metric(store, flt, window, group_by, lambda: GOLDEN_NOW)

    return run_metric


def keys(rows):
    return [r["key"] for r in rows]


def approx_row(row):
    return {k: pytest.approx(v) if isinstance(v, float) else v for k, v in row.items()}


# cycle ------------------------------------------------------------------------------------
# Resolved in the default window [2025-01-01, 2025-04-01): ABC-1..5. ABC-1 never went
# through an active status, which leaves ABC-2, ABC-3, ABC-4 and ABC-5 with
#   cycle 5, 9, 8, 10            mean 32 / 4 = 8      sorted 5, 8, 9, 10
#   lead 10, 11, 9, 12           mean 42 / 4 = 10.5   sorted 9, 10, 11, 12
#   wait 5, 7, 3, 4              mean 19 / 4 = 4.75   sorted 3, 4, 5, 7
#   active 5, 4, 6, 8            mean 23 / 4 = 5.75   sorted 4, 5, 6, 8
#   flow efficiency 5/10, 4/11, 6/9, 8/12, in percent 50, 400/11, 200/3, 200/3
# With four sorted values, p50 sits halfway between the 2nd and 3rd, p85 at 0.55 and p95 at
# 0.85 of the way from the 3rd to the 4th.

CYCLE_METRICS = ["cycle", "lead", "wait", "active", "flow_efficiency"]


def stats(row):
    return (row["n"], row["mean"], row["p50"], row["p85"], row["p95"])


def by_metric(rows):
    return {r["metric"]: r for r in rows}


def test_cycle_statistics_over_the_default_90_day_window(run):
    result = run(cycle.run)

    assert [r["metric"] for r in result.rows] == CYCLE_METRICS
    assert {r["metric"]: stats(r) for r in result.rows} == {
        "cycle": (4, 8, 8.5, pytest.approx(9.55), pytest.approx(9.85)),
        "lead": (4, 10.5, 10.5, pytest.approx(11.55), pytest.approx(11.85)),
        "wait": (4, 4.75, 4.5, pytest.approx(6.1), pytest.approx(6.7)),
        "active": (4, 5.75, 5.5, pytest.approx(7.1), pytest.approx(7.7)),
        "flow_efficiency": (
            4,
            pytest.approx((50 + 400 / 11 + 200 / 3 + 200 / 3) / 4),
            pytest.approx((50 + 200 / 3) / 2),
            pytest.approx(200 / 3),
            pytest.approx(200 / 3),
        ),
    }
    assert {r["metric"]: r["unit"] for r in result.rows} == {
        "cycle": "days",
        "lead": "days",
        "wait": "days",
        "active": "days",
        "flow_efficiency": "%",
    }
    assert result.meta["window"] == {
        "since": at("2025-01-01"),
        "until": GOLDEN_NOW,
        "through": None,
    }
    assert result.meta["by"] == "resolved"


def test_cycle_columns_put_the_group_first_and_the_unit_last(run):
    assert list(run(cycle.run).rows[0]) == ["metric", "n", "mean", "p50", "p85", "p95", "unit"]
    assert list(run(cycle.run, group_by="type").rows[0]) == [
        "type",
        "metric",
        "n",
        "mean",
        "p50",
        "p85",
        "p95",
        "unit",
    ]


def test_cycle_reports_issues_left_out_for_never_being_active(run):
    result = run(cycle.run)

    assert result.meta["excluded_from_cycle"] == 1
    assert result.meta["counts"] == {"issues": 4}
    assert any("never entered an active stage" in note for note in result.meta["notes"])


def test_cycle_window_reaches_back_with_since(run):
    # ABC-8 joins with cycle 10: sorted 5, 8, 9, 10, 10.
    cycle_row = by_metric(run(cycle.run, since="2024-01-01").rows)["cycle"]

    assert (cycle_row["n"], cycle_row["p50"]) == (5, 9)


def test_cycle_by_created_moves_the_window_to_creation(run):
    # Created since 01-15 and resolved: ABC-1 (left out), ABC-3, ABC-4, ABC-5.
    by_resolved = by_metric(run(cycle.run, since="2025-01-15").rows)
    by_created = run(cycle.run, since="2025-01-15", by="created")

    assert by_resolved["cycle"]["n"] == 4
    assert stats(by_metric(by_created.rows)["cycle"]) == (
        3,
        9,
        9,
        pytest.approx(9.7),
        pytest.approx(9.9),
    )
    assert by_created.meta["by"] == "created"


def test_cycle_group_by_type(run):
    # Bug: ABC-3. Story: ABC-2, ABC-4, ABC-5 with cycle 5, 8, 10. Task: ABC-1, left out.
    result = run(cycle.run, group_by="type")

    assert [(r["type"], r["metric"]) for r in result.rows] == [
        *(("Bug", metric) for metric in CYCLE_METRICS),
        *(("Story", metric) for metric in CYCLE_METRICS),
    ]
    story = by_metric(r for r in result.rows if r["type"] == "Story")
    assert stats(story["cycle"]) == (
        3,
        pytest.approx(23 / 3),
        8,
        pytest.approx(9.4),
        pytest.approx(9.8),
    )
    assert result.meta["notes"] == ["1 resolved issue left out: never entered an active stage"]


def test_cycle_group_by_label_counts_multi_label_issues_in_each_group(run):
    # backend: ABC-2, ABC-3, ABC-5 with cycle 5, 9, 10. frontend: ABC-4, ABC-5 with 8, 10.
    result = run(cycle.run, group_by="label")

    assert [(r["label"], r["n"], r["p50"]) for r in result.rows if r["metric"] == "cycle"] == [
        ("backend", 3, 9),
        ("frontend", 2, 9),
    ]
    assert "1 issue counts in more than one label group" in result.meta["notes"]


def test_cycle_honors_filters(run):
    result = run(cycle.run, types=["Story"], where="flow_efficiency > 0.6")

    assert by_metric(result.rows)["cycle"]["n"] == 2
    assert result.meta["filter"] == "type = Story and flow_efficiency > 0.6"


def test_cycle_command_json(cli, golden_env):
    result = cli("cycle-time", "--json")

    payload = json.loads(result.stdout)
    assert payload["meta"]["excluded_from_cycle"] == 1
    assert payload["meta"]["window"] == {
        "since": "2025-01-01T00:00:00+00:00",
        "until": "2025-04-01T00:00:00+00:00",
        "through": None,
    }
    assert by_metric(payload["data"])["cycle"]["p85"] == pytest.approx(9.55)


# issues -----------------------------------------------------------------------------------


def test_issues_without_a_window_lists_everything(run):
    result = run(issues.run)

    assert len(result.rows) == 10
    assert result.meta["window"] is None
    assert result.meta["counts"] == {"issues": 10}


def test_issues_rows_carry_every_derived_field(run):
    abc5 = next(r for r in run(issues.run).rows if r["key"] == "ABC-5")

    assert abc5 == approx_row(
        {
            "key": "ABC-5",
            "summary": "Summary of ABC-5",
            "type": "Story",
            "status": "Done",
            "stage": "done",
            "created": at("2025-03-03"),
            "resolved": at("2025-03-15"),
            "cycle_time": 10.0,
            "lead_time": 12.0,
            "wait_time": 4.0,
            "active_time": 8.0,
            "flow_efficiency": 8 / 12,
            "age": None,
            "reopens": 0,
            "back_transitions": 1,
        }
    )


def test_issues_window_applies_only_when_given(run):
    resolved = run(issues.run, since="2025-01-01")
    created = run(issues.run, since="2025-03-15", by="created")

    assert sorted(keys(resolved.rows)) == ["ABC-1", "ABC-2", "ABC-3", "ABC-4", "ABC-5"]
    assert keys(created.rows) == ["ABC-7", "ABC-9", "ABC-10"]
    assert created.meta["window"] == {
        "since": at("2025-03-15"),
        "until": None,
        "through": None,
    }


def test_issues_until_bounds_the_window(run):
    result = run(issues.run, until="2025-02-01")

    assert keys(result.rows) == ["ABC-8", "ABC-2"]


def test_issues_until_counts_through_that_day(run):
    result = run(issues.run, since="2025-02-11", until="2025-02-11")

    assert keys(result.rows) == ["ABC-1"]
    assert result.meta["window"]["through"] == at("2025-02-11")


def test_issues_show_age_for_open_active_issues(run):
    ages = {r["key"]: r["age"] for r in run(issues.run).rows}

    assert (ages["ABC-6"], ages["ABC-9"], ages["ABC-10"], ages["ABC-7"]) == (30, 9, 2, None)


def test_issues_group_by_type(run):
    result = run(issues.run, group_by="type", since="2025-01-01")

    assert [(r["type"], r["key"]) for r in result.rows] == [
        ("Bug", "ABC-3"),
        ("Story", "ABC-2"),
        ("Story", "ABC-4"),
        ("Story", "ABC-5"),
        ("Task", "ABC-1"),
    ]


def test_issues_group_by_week_uses_the_window_date_field(run):
    result = run(issues.run, group_by="week", since="2025-03-01")

    assert [(r["week"], r["key"]) for r in result.rows] == [
        ("2025-W11", "ABC-4"),
        ("2025-W11", "ABC-5"),
    ]


def test_issues_group_by_label_notes_multi_group_issues(run):
    result = run(issues.run, group_by="label")

    assert [r["key"] for r in result.rows if r["label"] == "(none)"] == [
        "ABC-8",
        "ABC-1",
        "ABC-7",
        "ABC-10",
    ]
    assert result.meta["notes"] == ["1 issue counts in more than one label group"]
    assert result.meta["counts"] == {"issues": 10}


def test_issues_relative_window_bounds_use_the_injected_clock(run):
    result = run(issues.run, since="-14d", by="created")

    assert result.meta["window"]["since"] == GOLDEN_NOW - timedelta(days=14)
    assert keys(result.rows) == ["ABC-7", "ABC-9", "ABC-10"]


# throughput -------------------------------------------------------------------------------
# The default window, Wednesday 2025-01-01 to Tuesday 2025-04-01, holds the whole ISO weeks
# 2025-W02..W13. ABC-2 was resolved in W04, ABC-1 and ABC-3 in W07, ABC-4 and ABC-5 in W11.

WEEKS = [f"2025-W{n:02d}" for n in range(2, 14)]
WEEKLY_STDEV = math.sqrt(83 / 132)


def test_throughput_counts_every_week_including_empty_ones(run):
    result = run(throughput.run)

    assert list(result.rows[0]) == ["week", "issues"]
    assert result.meta["bucket"] == "week"
    assert [r["week"] for r in result.rows] == WEEKS
    counts = {r["week"]: r["issues"] for r in result.rows}
    assert counts == {
        week: {"2025-W04": 1, "2025-W07": 2, "2025-W11": 2}.get(week, 0) for week in WEEKS
    }


def test_throughput_leaves_out_partial_weeks_at_either_end(run):
    result = run(throughput.run)

    assert result.meta["window"] == {
        "since": at("2025-01-06"),
        "until": at("2025-03-31"),
        "through": at("2025-03-30"),
    }
    assert "partial weeks at either end left out" in result.meta["notes"]
    whole = run(throughput.run, since="2025-01-06", until="2025-03-30")
    assert whole.meta["window"] == result.meta["window"]
    assert not any("partial" in note for note in whole.meta["notes"])


def test_throughput_leaves_out_partial_months_at_either_end(run):
    result = run(throughput.run, group_by="month", since="2025-01-15", until="2025-03-31")

    assert [r["month"] for r in result.rows] == ["2025-02", "2025-03"]
    assert "partial months at either end left out" in result.meta["notes"]
    trimmed = run(throughput.run, group_by="month", since="2025-01-15", until="2025-03-15")
    assert [r["month"] for r in trimmed.rows] == ["2025-02"]
    assert "partial months at either end left out" in trimmed.meta["notes"]


def test_throughput_without_a_whole_week_says_to_widen_the_window(run):
    result = run(throughput.run, since="2025-01-07", until="2025-01-10")

    assert result.rows == []
    assert "no whole week in the window; widen --since" in result.meta["notes"]


def test_throughput_variation_statistics(run):
    result = run(throughput.run)

    assert result.meta["summary"] == [
        approx_row(
            {
                "weeks": 12,
                "total": 5,
                "mean": 5 / 12,
                "stdev": WEEKLY_STDEV,
                "min": 0,
                "max": 2,
                "cv": WEEKLY_STDEV / (5 / 12),
            }
        )
    ]
    assert result.meta["counts"] == {"issues": 5}


def test_throughput_group_by_type_gives_each_type_every_week(run):
    result = run(throughput.run, group_by="type")

    assert len(result.rows) == 3 * 12
    story = {r["week"]: r["issues"] for r in result.rows if r["type"] == "Story"}
    assert (story["2025-W04"], story["2025-W11"], sum(story.values())) == (1, 2, 3)
    totals = {s["type"]: s["total"] for s in result.meta["summary"]}
    assert totals == {"Bug": 1, "Story": 3, "Task": 1}


def test_throughput_group_by_month_switches_to_monthly_buckets(run):
    result = run(throughput.run, group_by="month")

    assert result.meta["bucket"] == "month"
    assert [(r["month"], r["issues"]) for r in result.rows] == [
        ("2025-01", 1),
        ("2025-02", 2),
        ("2025-03", 2),
    ]
    assert result.meta["summary"][0]["stdev"] == pytest.approx(math.sqrt(1 / 3))


def test_throughput_with_no_matching_issues_still_lists_the_weeks(run):
    result = run(throughput.run, where="reopens > 5")

    assert [r["issues"] for r in result.rows] == [0] * 12
    assert result.meta["summary"][0]["cv"] is None


# aging ------------------------------------------------------------------------------------
# Open issues in an active stage: ABC-6 (age 30), ABC-9 (9), ABC-10 (2). The reference cycle
# times of issues resolved in the last 90 days are 5, 8, 9, 10: p50 8.5, p85 9.55.


def test_aging_ranks_open_active_issues_against_recent_cycle_times(run):
    result = run(aging.run)

    assert [(r["key"], r["age"], r["marker"]) for r in result.rows] == [
        ("ABC-6", 30, "> p85"),
        ("ABC-9", 9, "> p50"),
        ("ABC-10", 2, ""),
    ]
    reference = result.meta["reference"]
    assert (reference["p50"], reference["p85"], reference["samples"]) == (
        8.5,
        pytest.approx(9.55),
        4,
    )
    assert result.meta["window"] is None


def test_aging_reference_uses_the_same_filters(run):
    result = run(aging.run, types=["Bug"])

    assert [(r["key"], r["marker"]) for r in result.rows] == [("ABC-6", "> p85")]
    assert (result.meta["reference"]["p50"], result.meta["reference"]["samples"]) == (9, 1)


def test_aging_without_reference_samples_marks_nothing(run):
    result = run(aging.run, types=["Task"])

    assert [(r["key"], r["marker"]) for r in result.rows] == [("ABC-9", "")]
    assert result.meta["reference"]["samples"] == 0
    assert any("no issues resolved" in note for note in result.meta["notes"])


def test_aging_ignores_a_window(run):
    result = run(aging.run, since="2025-03-29")

    assert len(result.rows) == 3


def test_aging_group_by_label(run):
    result = run(aging.run, group_by="label")

    assert [(r["label"], r["key"]) for r in result.rows] == [
        ("(none)", "ABC-10"),
        ("backend", "ABC-9"),
        ("frontend", "ABC-6"),
    ]


# rework -----------------------------------------------------------------------------------
# Resolved in the default window: ABC-1..5. ABC-3 reopened once; ABC-4 and ABC-5 each moved
# from active back to the queue once.


def test_rework_share_and_totals(run):
    result = run(rework.run)

    assert result.meta["summary"] == [
        {
            "issues": 5,
            "reworked": 3,
            "share": pytest.approx(0.6),
            "reopens": 1,
            "back_transitions": 2,
        }
    ]
    assert result.meta["counts"] == {"issues": 5}


def test_rework_ranks_reworked_issues(run):
    result = run(rework.run)

    assert [(r["key"], r["reopens"], r["back_transitions"], r["rework"]) for r in result.rows] == [
        ("ABC-3", 1, 0, 1),
        ("ABC-4", 0, 1, 1),
        ("ABC-5", 0, 1, 1),
    ]


def test_rework_window_and_grouping(run):
    wider = run(rework.run, since="2024-01-01")
    by_type = run(rework.run, group_by="type")

    assert (wider.meta["summary"][0]["issues"], wider.meta["summary"][0]["share"]) == (6, 0.5)
    assert [(s["type"], s["issues"], s["reworked"]) for s in by_type.meta["summary"]] == [
        ("Bug", 1, 1),
        ("Story", 3, 2),
        ("Task", 1, 0),
    ]
    assert [(r["type"], r["key"]) for r in by_type.rows] == [
        ("Bug", "ABC-3"),
        ("Story", "ABC-4"),
        ("Story", "ABC-5"),
    ]


# status-time ------------------------------------------------------------------------------
# Days per status for ABC-1..5, clipped at resolved:
#   To Do 10, 5, 2, 1 + 2, 2   In Progress 5, 2 + 2, 2 + 4, 2 + 6   Done (before the reopen)
#   5 for ABC-3   Blocked 2 for ABC-5. The total, 52 days, equals the sum of their lead times.


def test_status_time_per_status_clipped_at_resolved(run):
    result = run(status_time.run)

    assert result.rows == [
        approx_row(r)
        for r in [
            {
                "status": "In Progress",
                "stage": "active",
                "issues": 4,
                "median_days": 5.5,
                "p85_days": 7.1,
                "total_days": 23.0,
                "share": 23 / 52,
            },
            {
                "status": "To Do",
                "stage": "queue",
                "issues": 5,
                "median_days": 3.0,
                "p85_days": 7.0,
                "total_days": 22.0,
                "share": 22 / 52,
            },
            {
                "status": "Done",
                "stage": "done",
                "issues": 1,
                "median_days": 5.0,
                "p85_days": 5.0,
                "total_days": 5.0,
                "share": 5 / 52,
            },
            {
                "status": "Blocked",
                "stage": "queue",
                "issues": 1,
                "median_days": 2.0,
                "p85_days": 2.0,
                "total_days": 2.0,
                "share": 2 / 52,
            },
        ]
    ]


def test_status_time_clips_open_issues_at_now(run):
    # Created since 03-15: ABC-7 (To Do 12 days), ABC-9 (To Do 3, In Progress 9),
    # ABC-10 (To Do 2, In Progress 2), all still open at GOLDEN_NOW.
    result = run(status_time.run, since="2025-03-15", by="created")

    assert [(r["status"], r["issues"], r["median_days"], r["total_days"]) for r in result.rows] == [
        ("To Do", 3, 3, 17),
        ("In Progress", 2, 5.5, 11),
    ]
    assert result.meta["counts"] == {"issues": 3}


def test_status_time_shares_add_up_within_each_group(run):
    result = run(status_time.run, group_by="type")

    story = {r["status"]: r["total_days"] for r in result.rows if r["type"] == "Story"}
    assert story == {"In Progress": 19, "To Do": 10, "Blocked": 2}
    for group in ("Bug", "Story", "Task"):
        shares = [r["share"] for r in result.rows if r["type"] == group]
        assert sum(shares) == pytest.approx(1)
