"""Forecast: the simulation by hand-checkable cases, then the golden dataset end to end."""

import random
from datetime import timedelta

import pytest

from jirastat.filters.compile import compile_filter
from jirastat.filters.options import Window, build_filter, build_window
from jirastat.metrics import forecast
from jirastat.metrics.forecast import ForecastError, at_least, items_within, weeks_to_finish, within

from fixtures import GOLDEN_NOW, at, build_store

# Whole ISO weeks in the default history window (2025-01-01 to 2025-04-01):
# 2025-01-06 to 2025-03-31, weeks W02 to W13, with resolutions in W04 (1), W07 (2), W11 (2).
GOLDEN_SAMPLES = [0, 0, 1, 0, 0, 2, 0, 0, 0, 2, 0, 0]


def test_constant_throughput_finishes_in_exactly_items_over_rate_weeks():
    weeks = weeks_to_finish([2], items=10, trials=50, rng=random.Random(1))

    assert weeks == [5] * 50


def test_a_partial_last_week_counts_as_a_whole_week():
    assert weeks_to_finish([3], items=10, trials=5, rng=random.Random(1)) == [4] * 5


def test_nothing_left_needs_no_weeks():
    assert weeks_to_finish([2], items=0, trials=3, rng=random.Random(1)) == [0, 0, 0]


def test_items_within_sums_one_draw_per_week():
    assert items_within([2], weeks=3, trials=4, rng=random.Random(1)) == [6] * 4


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
    weeks = sorted(weeks_to_finish([0, 1, 3, 6], items=40, trials=2000, rng=rng))
    items = sorted(items_within([0, 1, 3, 6], weeks=8, trials=2000, rng=rng))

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


@pytest.fixture
def run(store):
    def run_forecast(*, since=None, until=None, items=None, start=None, deadline=None, **filters):
        flt = compile_filter(build_filter(**filters), GOLDEN_NOW)
        window = build_window(since, until, None, GOLDEN_NOW)
        return forecast.run(
            store,
            flt,
            window,
            lambda: GOLDEN_NOW,
            items=items,
            start=start and at(start),
            deadline=deadline and at(deadline),
        )

    return run_forecast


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
