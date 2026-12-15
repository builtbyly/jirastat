"""Forecast: the simulation by hand-checkable cases, then the golden dataset end to end."""

import random
from datetime import timedelta

import pytest

from jirastat.filters.compile import compile_filter
from jirastat.filters.options import Window, build_filter, build_window
from jirastat.metrics import forecast
from jirastat.metrics.forecast import (
    ForecastError,
    Week,
    at_least,
    items_within,
    weeks_to_finish,
    within,
)

from fixtures import GOLDEN_NOW, at, build_store, make_issue, status_ref

# Whole ISO weeks in the default history window (2025-01-01 to 2025-04-01):
# 2025-01-06 to 2025-03-31, weeks W02 to W13, with resolutions in W04 (1), W07 (2), W11 (2).
GOLDEN_SAMPLES = [0, 0, 1, 0, 0, 2, 0, 0, 0, 2, 0, 0]


def test_constant_throughput_finishes_in_exactly_items_over_rate_weeks():
    weeks = weeks_to_finish([Week(2, 0)], items=10, trials=50, rng=random.Random(1))

    assert weeks == [5] * 50


def test_a_partial_last_week_counts_as_a_whole_week():
    assert weeks_to_finish([Week(3, 0)], items=10, trials=5, rng=random.Random(1)) == [4] * 5


def test_nothing_left_needs_no_weeks():
    assert weeks_to_finish([Week(2, 0)], items=0, trials=3, rng=random.Random(1)) == [0, 0, 0]


def test_items_within_sums_one_draw_per_week():
    assert items_within([Week(2, 0)], items=10, weeks=3, trials=4, rng=random.Random(1)) == [6] * 4


def test_work_that_joins_each_week_slows_the_finish():
    # 2 done and 1 joining a week leave 1 fewer a week: 10 items take 10 weeks.
    assert weeks_to_finish([Week(2, 1)], items=10, trials=3, rng=random.Random(1)) == [10] * 3


def test_work_that_joins_as_fast_as_it_is_done_never_finishes():
    assert weeks_to_finish([Week(1, 1)], items=10, trials=3, rng=random.Random(1)) == [None] * 3


def test_work_that_leaves_finishes_sooner():
    # 1 done and 1 more leaving than joining: 2 fewer a week, so 10 items take 5 weeks.
    assert weeks_to_finish([Week(1, -1)], items=10, trials=3, rng=random.Random(1)) == [5] * 3


def test_a_simulated_week_replays_what_was_done_and_what_joined_in_the_same_past_week():
    # Each past week leaves the items where they were. Drawn apart, 2 done could pair
    # with 0 joined and finish the item.
    past = [Week(2, 2), Week(0, 0)]

    assert weeks_to_finish(past, items=1, trials=200, rng=random.Random(1)) == [None] * 200


def test_items_by_a_deadline_stop_at_what_there_was_to_do():
    # 3 done and 1 joining a week, for 3 weeks: 9 done, but only 4 + 3 existed.
    assert items_within([Week(3, 1)], items=4, weeks=3, trials=2, rng=random.Random(1)) == [7, 7]


def test_items_by_a_deadline_never_go_below_zero():
    # More left than there was: nothing done, not a negative count.
    assert items_within([Week(0, -2)], items=1, weeks=1, trials=2, rng=random.Random(1)) == [0, 0]


def test_within_takes_the_weeks_that_enough_futures_finish_in():
    weeks = list(range(1, 11))  # ten futures finishing in 1..10 weeks

    assert within(weeks, 0.5) == 5
    assert within(weeks, 0.85) == 9
    assert within(weeks, 0.95) == 10


def test_at_least_takes_the_items_that_enough_futures_reach():
    items = list(range(1, 11))  # ten futures finishing 1..10 items

    assert at_least(items, 0.5) == 6
    assert at_least(items, 0.85) == 2
    assert at_least(items, 0.95) == 1


def test_futures_that_never_finish_have_no_weeks():
    assert within([3, 4, None, None], 0.5) == 4
    assert within([3, 4, None, None], 0.85) is None


def test_higher_confidence_never_promises_sooner_or_more():
    rng = random.Random(7)
    past = [Week(done, 0) for done in (0, 1, 3, 6)]
    weeks = sorted(weeks_to_finish(past, items=40, trials=2000, rng=rng))
    items = sorted(items_within(past, items=40, weeks=8, trials=2000, rng=rng))

    assert [within(weeks, c) for c in forecast.CONFIDENCES] == sorted(
        within(weeks, c) for c in forecast.CONFIDENCES
    )
    assert [at_least(items, c) for c in forecast.CONFIDENCES] == sorted(
        (at_least(items, c) for c in forecast.CONFIDENCES), reverse=True
    )


@pytest.fixture(scope="module")
def store(tmp_path_factory):
    s = build_store(tmp_path_factory.mktemp("forecast") / "team.duckdb")
    yield s
    s.close()


def run_forecast(
    store, *, since=None, until=None, items=None, start=None, deadline=None, growth=False, **filters
):
    """The forecast as the CLI runs it: --epic filters the items and the history on the
    current epic, and --growth replays the epic's memberships among the other filters."""
    flt = compile_filter(build_filter(**filters), GOLDEN_NOW)
    window = build_window(since, until, None, GOLDEN_NOW)
    others = {name: value for name, value in filters.items() if name != "epics"}
    replayed = forecast.Growth(
        compile_filter(build_filter(**others), GOLDEN_NOW), tuple(filters.get("epics", ()))
    )
    return forecast.run(
        store,
        flt,
        window,
        lambda: GOLDEN_NOW,
        items=items,
        start=start and at(start),
        deadline=deadline and at(deadline),
        growth=replayed if growth else None,
    )


@pytest.fixture
def run(store):
    return lambda **options: run_forecast(store, **options)


def test_history_never_reaches_before_the_synced_data(run):
    result = run(since="2024-06-01", items=3)

    # The first issue was created on Sunday 2024-09-01: history starts the Monday after.
    assert result.meta["history"]["since"] == at("2024-09-02")
    assert "history starts with the synced data, 2024-09-02" in result.meta["notes"]
    assert not any("synced data" in note for note in run(items=3).meta["notes"])


def test_an_until_after_today_points_to_the_deadline(run):
    with pytest.raises(forecast.ForecastError, match="for a deadline, use --deadline 2025-06-30"):
        run(until="2025-06-30", items=3)


def test_an_until_of_today_is_the_default_history(run):
    assert run(until="2025-04-01", items=3).meta["history"] == run(items=3).meta["history"]


def test_the_history_line_gives_weeks_start_spread_and_mean(run):
    assert "history: 12 weeks from 2025-01-06, 0-2 a week, mean 0.4" in run(items=3).meta["notes"]


def test_history_is_the_whole_weeks_of_the_window(run):
    result = run(items=3)

    assert result.meta["samples"] == GOLDEN_SAMPLES
    assert result.meta["history"] == {
        "since": at("2025-01-06"),
        "until": at("2025-03-31"),
        "through": at("2025-03-30"),
    }
    summary = result.meta["summary"][0]
    assert summary["history_weeks"] == 12
    assert summary["per_week"] == pytest.approx(5 / 12)


def test_items_default_to_the_open_issues_that_match_the_filters(run, store):
    open_issues = store.scalar("SELECT count(*) FROM issues WHERE resolved IS NULL")

    result = run()

    assert result.meta["summary"][0]["items"] == open_issues
    assert f"{open_issues} items: open issues matching the filters" in result.meta["notes"]


def test_rows_give_weeks_and_finish_date_per_confidence(run):
    result = run(items=3, start="2025-04-07")

    assert [r["chance"] for r in result.rows] == list(forecast.CONFIDENCES)
    assert list(result.rows[0]) == ["chance", "weeks", "finish"]
    for row in result.rows:
        # The last day of the last week: 2 weeks from a Monday end on the second Sunday.
        assert row["finish"] == at("2025-04-06") + timedelta(weeks=row["weeks"])
    weeks = [r["weeks"] for r in result.rows]
    assert weeks == sorted(weeks) and weeks[0] >= 2  # at most 2 resolutions in any week


def test_start_defaults_to_now(run):
    assert run(items=3).meta["summary"][0]["start"] == GOLDEN_NOW


def test_a_deadline_adds_the_items_done_by_then_and_the_chance_of_finishing(run):
    result = run(items=3, start="2025-04-07", deadline="2025-06-02")

    assert list(result.rows[0]) == ["chance", "weeks", "finish", "by_deadline"]
    summary = result.meta["summary"][0]
    assert summary["deadline"] == at("2025-06-02")
    assert summary["deadline_weeks"] == 8
    assert 0 < summary["chance_all"] < 1
    by_deadline = [r["by_deadline"] for r in result.rows]
    assert by_deadline == sorted(by_deadline, reverse=True)


def test_a_deadline_mid_week_counts_whole_weeks_and_says_so(run):
    result = run(items=3, start="2025-04-07", deadline="2025-06-05")

    assert result.meta["summary"][0]["deadline_weeks"] == 8
    assert "deadline: 8 whole weeks; the 4 days after are left out" in (result.meta["notes"])


def test_a_deadline_counts_its_own_day(run):
    result = run(items=3, start="2025-04-07", deadline="2025-06-01")

    assert result.meta["summary"][0]["deadline_weeks"] == 8
    assert not any(note.startswith("deadline:") for note in result.meta["notes"])


def test_a_deadline_needs_a_whole_week(run):
    with pytest.raises(forecast.ForecastError, match="leaves no whole week"):
        run(items=3, start="2025-04-07", deadline="2025-04-12")


def test_the_same_inputs_give_the_same_forecast(run):
    assert run(items=3).rows == run(items=3).rows


def test_every_forecast_says_it_assumes_no_new_work(run):
    assert forecast.SCOPE_NOTE in run(items=3).meta["notes"]


def test_short_history_is_flagged(run):
    result = run(items=3, since="2025-02-03")

    assert result.meta["summary"][0]["history_weeks"] == 8
    assert forecast.SCOPE_NOTE in result.meta["notes"]
    assert not any("rough" in n for n in result.meta["notes"])
    short = run(items=3, since="2025-02-10")
    assert "only 7 weeks of history; treat the forecast as rough" in short.meta["notes"]


def test_history_without_resolutions_fails_with_the_fix(run):
    with pytest.raises(ForecastError, match="no issues resolved .* widen --since"):
        run(items=3, since="2025-03-17")


def test_a_window_without_a_whole_week_fails(run):
    with pytest.raises(ForecastError, match="no whole week"):
        run(items=3, since="2025-03-26")


def test_a_deadline_before_the_start_fails(run):
    with pytest.raises(ForecastError, match="--deadline .* after the start"):
        run(items=3, start="2025-04-07", deadline="2025-04-01")


def test_negative_items_fail(run):
    with pytest.raises(ForecastError, match="--items"):
        run(items=-1)


def test_a_deadline_gives_a_verdict_and_a_headline_that_leads_with_the_answer(run):
    result = run(items=3, start="2025-04-07", deadline="2025-06-02")
    summary = result.meta["summary"][0]
    weeks = {r["chance"]: r for r in result.rows}

    assert result.meta["verdict"] in ("on_track", "at_risk", "off_track")
    assert result.meta["headline"] == [
        f"{forecast.VERDICTS[result.meta['verdict']]} for 2025-06-02: "
        f"{summary['chance_all'] * 100:.1f}% chance of all 3 items",
        f"By then: 85% sure of at least {weeks[0.85]['by_deadline']} done",
        f"All 3 done: 50% by {weeks[0.5]['finish']:%Y-%m-%d}, "
        f"85% by {weeks[0.85]['finish']:%Y-%m-%d}",
    ]


@pytest.mark.parametrize(
    ("chance", "verdict"),
    [
        (1.0, "on_track"),
        (0.85, "on_track"),
        (0.849, "at_risk"),
        (0.5, "at_risk"),
        (0.49, "off_track"),
    ],
)
def test_the_verdict_follows_the_chance_of_finishing_by_the_deadline(chance, verdict):
    assert forecast.verdict(chance) == verdict


def test_without_a_deadline_the_headline_gives_only_the_finish_dates(run):
    result = run(items=3, start="2025-04-07")

    assert "verdict" not in result.meta
    assert len(result.meta["headline"]) == 1
    assert result.meta["headline"][0].startswith("All 3 done: 50% by ")


def test_nothing_left_says_so(run):
    assert run(items=0, deadline="2025-06-02").meta["headline"][0] == (
        "On track for 2025-06-02: nothing left to finish"
    )


def test_a_future_that_never_finishes_reads_as_not_in_ten_years():
    assert forecast.finish_text(None) == "not in 10 years"


def test_items_by_the_deadline_never_exceed_the_items(run):
    result = run(items=1, start="2025-04-07", deadline="2025-12-01")

    assert all(row["by_deadline"] <= 1 for row in result.rows)
    assert result.meta["headline"][1] == "By then: 85% sure of at least 1 done"


def test_a_deadline_counts_whole_days_when_now_has_a_time_of_day(store):
    noon = GOLDEN_NOW + timedelta(hours=12)  # Tuesday 2025-04-01 12:00
    flt = compile_filter(build_filter(), noon)
    result = forecast.run(
        store, flt, Window(), lambda: noon, items=3, start=None, deadline=at("2025-04-14")
    )

    # 2025-04-01 through 2025-04-14 is exactly two weeks.
    assert result.meta["summary"][0]["deadline_weeks"] == 2
    assert not any(note.startswith("deadline:") for note in result.meta["notes"])


# growth -----------------------------------------------------------------------------------
# Issues created per history week, W02 to W13: ABC-2 (01-10) in W02; ABC-1 and ABC-3 (02-01)
# in W05; ABC-6 (02-15) in W07; ABC-4 (03-01) in W09; ABC-5 (03-03) in W10; ABC-7 and ABC-9
# (03-20) in W12; ABC-10 (03-28) in W13. ABC-8 is from 2024. 9 joined, 5 resolved.
GOLDEN_CREATED = [1, 0, 0, 2, 0, 1, 0, 1, 1, 0, 2, 1]


@pytest.fixture(scope="module")
def grown(store):
    return run_forecast(store, items=3, growth=True)


def test_growth_replays_the_issues_created_in_each_history_week(grown):
    assert grown.meta["growth"] is True
    assert grown.meta["joined"] == GOLDEN_CREATED
    assert grown.meta["samples"] == GOLDEN_SAMPLES
    assert grown.meta["summary"][0]["joined_per_week"] == pytest.approx(9 / 12)


def test_the_growth_line_gives_the_spread_and_mean_of_what_joined(run):
    notes = run(items=2, epics=("ABC-100",), growth=True).meta["notes"]

    assert "growth: 0 to 1 joined a week, mean 0.2" in notes
    assert forecast.SCOPE_NOTE not in notes


def test_work_that_outgrows_the_pace_keeps_only_the_weekly_ranges_in_its_notes(grown):
    assert grown.meta["notes"] == ["closed 0 to 2 a week, new work 0 to 2 a week"]


def test_work_that_outgrows_the_pace_mostly_never_finishes(grown):
    # A week adds 1/3 of an item on average (9 joined, 5 done in 12 weeks), with a variance
    # of 1.39, so about exp(-2 * 1/3 * 3 / 1.39) = 24% of futures ever clear 3 items.
    summary = grown.meta["summary"][0]

    assert [row["weeks"] for row in grown.rows] == [None] * 4
    assert 0.2 < summary["finishes"] < 0.3
    assert grown.meta["headline"] == [
        "3 items: not done at this pace",
        "New work: 0.8 a week. Closed: 0.4 a week.",
        "To finish in a year, close about 0.8 a week.",
    ]


def test_work_that_outgrows_the_pace_names_the_pace_that_finishes_it_in_a_year(run):
    # 0.75 joining a week and 39 items need 0.75 + 39 / 52 = 1.5 done a week to finish in
    # a year, against 5 / 12 = 0.4 now. A third of an item more each week clears 39 items
    # in about exp(-2 * 1/3 * 39 / 1.39), one future in 100 million.
    result = run(items=39, growth=True)
    summary = result.meta["summary"][0]

    assert summary["finishes"] == 0
    assert summary["year_pace"] == pytest.approx(1.5)
    assert result.meta["headline"] == [
        "39 items: not done at this pace",
        "New work: 0.8 a week. Closed: 0.4 a week.",
        "To finish in a year, close about 1.5 a week.",
    ]


def test_with_a_deadline_the_growth_headline_counts_what_joins(run):
    result = run(items=3, start="2025-04-07", deadline="2025-06-02", growth=True)
    summary = result.meta["summary"][0]
    weeks = {r["chance"]: r for r in result.rows}

    assert result.meta["headline"] == [
        f"{forecast.VERDICTS[result.meta['verdict']]} for 2025-06-02: "
        f"{summary['chance_all'] * 100:.1f}% chance of all 3 + growth",
        f"By then: 85% sure of at least {weeks[0.85]['by_deadline']} done",
        "3 items: not done at this pace",
        "New work: 0.8 a week. Closed: 0.4 a week.",
        "To finish in a year, close about 0.8 a week.",
    ]


def test_with_an_epic_growth_replays_what_joined_the_epic(run):
    # ABC-100 gains ABC-2, created in it on 01-10 (W02), and ABC-4 on 03-01 (W09). It
    # resolves as many, ABC-2 in W04 and ABC-4 in W11.
    result = run(items=3, epics=("ABC-100",), growth=True)

    assert result.meta["joined"] == [1, 0, 0, 0, 0, 0, 0, 1, 0, 0, 0, 0]
    assert "growth: 0 to 1 joined a week, mean 0.2" in result.meta["notes"]


def test_when_only_the_surest_row_never_finishes_the_headline_says_how_many_futures_do(run):
    # ABC-100 gains one item in 2 of the 12 weeks and resolves one in 2 others: no drift,
    # and a variance of 1/3 a week. From 2 items, about 2 * sqrt(2 / (pi * 520 / 3)) = 12%
    # of futures are still open after 520 weeks.
    result = run(items=2, epics=("ABC-100",), growth=True)
    summary = result.meta["summary"][0]
    weeks = {r["chance"]: r for r in result.rows}

    assert [row["weeks"] is None for row in result.rows] == [False, False, False, True]
    assert 0.85 <= summary["finishes"] < 0.95
    assert summary["year_pace"] == pytest.approx(2 / 12 + 2 / 52)
    assert result.meta["headline"] == [
        f"All 2 + growth: 50% by {weeks[0.5]['finish']:%Y-%m-%d}, "
        f"85% by {weeks[0.85]['finish']:%Y-%m-%d}",
        f"{summary['finishes'] * 100:.1f}% chance it is done within 10 years",
    ]


def test_work_that_shrinks_finishes_and_the_headline_gives_only_the_dates(run):
    # From W03, ABC-100 resolves ABC-2 (W04) and ABC-4 (W11) and gains only ABC-4 (W09):
    # it shrinks by 1/11 of an item a week, so every future clears its 1 item.
    result = run(items=1, epics=("ABC-100",), since="2025-01-13", growth=True)
    summary = result.meta["summary"][0]
    weeks = {r["chance"]: r for r in result.rows}

    assert summary["finishes"] == 1
    assert summary["year_pace"] == pytest.approx(1 / 11 + 1 / 52)
    assert result.meta["headline"] == [
        f"All 1 + growth: 50% by {weeks[0.5]['finish']:%Y-%m-%d}, "
        f"85% by {weeks[0.85]['finish']:%Y-%m-%d}",
    ]


def test_without_growth_nothing_joins(run):
    result = run(items=3)

    assert result.meta["growth"] is False
    assert result.meta["joined"] is None
    assert not {"joined_per_week", "finishes", "year_pace"} & set(result.meta["summary"][0])
    assert not any(note.startswith("growth:") for note in result.meta["notes"])


PARENT = "IssueParentAssociation"


def moves_issues():
    """Moves in and out of ABC-100 inside the default history, W02 to W13 of 2025."""
    return [
        # in ABC-100 since before the history, resolved in W02
        make_issue(
            "ABC-1", "2024-12-02", epic="ABC-100", transitions=[("2025-01-07", "To Do", "Done")]
        ),
        # leaves ABC-100 for ABC-200 in W03, so the epic filter no longer finds it
        make_issue(
            "ABC-2",
            "2024-12-03",
            epic="ABC-200",
            changes=[("2025-01-14", PARENT, "ABC-100", "ABC-200")],
        ),
        # joins ABC-100 in W04
        make_issue(
            "ABC-3", "2024-12-04", epic="ABC-100", changes=[("2025-01-21", PARENT, None, "ABC-100")]
        ),
        # a bug created in ABC-100 in W05
        make_issue("ABC-4", "2025-01-28", "Bug", epic="ABC-100"),
    ]


@pytest.fixture(scope="module")
def moves(tmp_path_factory):
    s = build_store(tmp_path_factory.mktemp("moves") / "team.duckdb", moves_issues())
    yield s
    s.close()


def test_epic_growth_counts_an_issue_that_left_for_another_epic(moves):
    result = run_forecast(moves, items=1, epics=("abc-100",), growth=True)

    assert result.meta["joined"] == [0, -1, 1, 1, 0, 0, 0, 0, 0, 0, 0, 0]
    assert "growth: -1 to 1 joined a week, mean 0.1" in result.meta["notes"]


def test_epic_growth_keeps_the_other_filters(moves):
    result = run_forecast(moves, items=1, epics=("ABC-100",), types=("Story",), growth=True)

    assert result.meta["joined"] == [0, -1, 1, 0, 0, 0, 0, 0, 0, 0, 0, 0]


def test_growth_without_an_epic_counts_the_issues_created(moves):
    result = run_forecast(moves, items=1, growth=True)

    assert result.meta["joined"] == [0, 0, 0, 1, 0, 0, 0, 0, 0, 0, 0, 0]


# growth judged by status --------------------------------------------------------------------
# With a filter on status, an issue is in the work while its status matches: it joins when
# its status starts to match and leaves when it stops. History weeks W02 to W13 of 2025, as
# above: W02 starts 01-06, W03 01-13, and so on to W13, which starts 03-24.
NOT_TO_DO = 'status != "To Do"'


def status_issues():
    return [
        # filed before the history, out of To Do in W03: joins in W03
        make_issue("ABC-1", "2024-12-02", transitions=[("2025-01-15", "To Do", "In Progress")]),
        # filed in W04 and still in To Do: never joins
        make_issue("ABC-2", "2025-01-21"),
        # in progress since before the history, back to To Do in W09: leaves in W09
        make_issue(
            "ABC-3",
            "2024-12-03",
            transitions=[
                ("2024-12-10", "To Do", "In Progress"),
                ("2025-02-25", "In Progress", "To Do"),
            ],
        ),
        # filed in W06, started in W07, resolved in W10: joins in W07, and its resolution is
        # done work, not leaving
        make_issue(
            "ABC-4",
            "2025-02-03",
            transitions=[
                ("2025-02-11", "To Do", "In Progress"),
                ("2025-03-04", "In Progress", "Done"),
            ],
        ),
    ]


@pytest.fixture(scope="module")
def statuses(tmp_path_factory):
    s = build_store(tmp_path_factory.mktemp("statuses") / "team.duckdb", status_issues())
    yield s
    s.close()


def test_with_a_status_filter_an_issue_joins_when_its_status_starts_to_match(statuses):
    result = run_forecast(statuses, items=1, where=NOT_TO_DO, growth=True)

    assert result.meta["joined"] == [0, 1, 0, 0, 0, 1, 0, -1, 0, 0, 0, 0]
    assert result.meta["samples"] == [0, 0, 0, 0, 0, 0, 0, 0, 1, 0, 0, 0]
    assert forecast.STATUS_NOTE in result.meta["notes"]


def test_a_named_filter_on_status_judges_the_status_of_the_time_too(statuses):
    named = {"started": NOT_TO_DO}
    result = run_forecast(
        statuses, items=1, filter_names=("started",), named_filters=named, growth=True
    )

    assert result.meta["joined"] == [0, 1, 0, 0, 0, 1, 0, -1, 0, 0, 0, 0]


def test_without_a_status_filter_growth_still_counts_the_issues_created(statuses):
    result = run_forecast(statuses, items=1, types=("Story",), growth=True)

    assert result.meta["joined"] == [0, 0, 1, 0, 1, 0, 0, 0, 0, 0, 0, 0]
    assert forecast.STATUS_NOTE not in result.meta["notes"]


def test_work_that_outgrows_the_pace_keeps_the_status_note(statuses):
    # Net, 1 joins and 1 is done in 12 weeks: with no drift, 20 items mostly never finish.
    result = run_forecast(statuses, items=20, where=NOT_TO_DO, growth=True)

    assert result.meta["brief"] is True
    assert result.meta["notes"] == [
        "closed 0 to 1 a week, new work -1 to 1 a week",
        forecast.STATUS_NOTE,
    ]


def test_the_stay_an_issue_is_in_now_reads_its_status_by_the_name_it_has_now(tmp_path):
    # The changelog keeps a status's name from the time of the move. ABC-1 moved to In
    # Progress in W03, a status since renamed Blocked: it is in the work from W03, as the
    # items count it. ABC-2, resolved in W07, joins as it resolves.
    renamed = make_issue(
        "ABC-1", "2024-12-02", transitions=[("2025-01-15", "To Do", "In Progress")]
    )
    renamed.json["fields"]["status"] = status_ref("Blocked")
    resolved = make_issue("ABC-2", "2024-12-03", transitions=[("2025-02-11", "To Do", "Done")])
    store = build_store(tmp_path / "s.duckdb", [renamed, resolved])

    result = run_forecast(store, where="status in (Blocked, Done)", growth=True)

    assert result.meta["joined"] == [0, 1, 0, 0, 0, 1, 0, 0, 0, 0, 0, 0]
    assert result.meta["items"] == 1
    store.close()


def status_moves_issues():
    """In ABC-100 while the status is out of To Do, W02 to W13 of 2025."""
    return [
        # moves into ABC-100 in W03 while in To Do, starts in W08: joins in W08
        make_issue(
            "ABC-1",
            "2024-12-04",
            epic="ABC-100",
            transitions=[("2025-02-18", "To Do", "In Progress")],
            changes=[("2025-01-14", PARENT, None, "ABC-100")],
        ),
        # started in W02, moves into ABC-100 in W09, resolved in W12: joins in W09
        make_issue(
            "ABC-2",
            "2024-12-05",
            epic="ABC-100",
            transitions=[
                ("2025-01-07", "To Do", "In Progress"),
                ("2025-03-19", "In Progress", "Done"),
            ],
            changes=[("2025-02-26", PARENT, None, "ABC-100")],
        ),
        # in progress in ABC-100 since before the history, leaves for ABC-200 in W11
        make_issue(
            "ABC-3",
            "2024-12-06",
            epic="ABC-200",
            transitions=[("2024-12-20", "To Do", "In Progress")],
            changes=[("2025-03-11", PARENT, "ABC-100", "ABC-200")],
        ),
        # in progress in ABC-100 since before the history, back to To Do in W04
        make_issue(
            "ABC-4",
            "2024-12-07",
            epic="ABC-100",
            transitions=[
                ("2024-12-21", "To Do", "In Progress"),
                ("2025-01-21", "In Progress", "To Do"),
            ],
        ),
    ]


@pytest.fixture(scope="module")
def status_moves(tmp_path_factory):
    s = build_store(tmp_path_factory.mktemp("status_moves") / "team.duckdb", status_moves_issues())
    yield s
    s.close()


def test_with_an_epic_and_a_status_filter_an_issue_is_in_the_work_while_both_hold(status_moves):
    result = run_forecast(status_moves, items=1, epics=("ABC-100",), where=NOT_TO_DO, growth=True)

    assert result.meta["joined"] == [0, 0, -1, 0, 0, 0, 1, 1, 0, -1, 0, 0]
    assert result.meta["samples"] == [0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 1, 0]
