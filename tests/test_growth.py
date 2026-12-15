"""Scope growth: epic memberships and the growth of each epic, over a dataset of epic moves.
Every expected number is worked out by hand from the comments in growth_issues()."""

import json

import pytest

from jirastat import clock, config
from jirastat.filters.compile import compile_filter
from jirastat.filters.options import build_filter, build_window
from jirastat.metrics import growth
from jirastat.metrics.growth import GrowthError

from fixtures import GOLDEN_NOW, at, build_store, golden_profile, make_issue

PARENT = "IssueParentAssociation"


def growth_issues():
    """ABC-100 starts on 2025-01-06, when ABC-1 goes active; ABC-200 on 2025-02-20, when
    ABC-9 does; nothing in ABC-300 ever goes active. The epics themselves are not synced."""
    return [
        make_issue(
            "ABC-1",
            "2025-01-01",
            epic="ABC-100",
            transitions=[
                ("2025-01-06", "To Do", "In Progress"),
                ("2025-01-10", "In Progress", "Done"),
            ],
        ),
        make_issue("ABC-2", "2025-01-02", epic="ABC-100"),
        make_issue("ABC-3", "2025-01-20", "Bug", epic="ABC-100"),
        # created with no epic, joins ABC-100 after work started
        make_issue(
            "ABC-4", "2024-12-15", epic="ABC-100", changes=[("2025-02-01", PARENT, None, "ABC-100")]
        ),
        # moves from ABC-100 to ABC-200: removed from one, added to the other
        make_issue(
            "ABC-5",
            "2025-01-03",
            epic="ABC-200",
            changes=[("2025-02-10", PARENT, "ABC-100", "ABC-200")],
        ),
        # leaves ABC-100 for no epic
        make_issue("ABC-6", "2025-01-04", changes=[("2025-03-01", PARENT, "ABC-100", None)]),
        # joins before work starts, leaves, and comes back: two stays
        make_issue(
            "ABC-7",
            "2025-01-05",
            epic="ABC-100",
            changes=[
                ("2025-01-05T12:00", PARENT, None, "ABC-100"),
                ("2025-02-15", PARENT, "ABC-100", None),
                ("2025-03-10", PARENT, None, "ABC-100"),
            ],
        ),
        make_issue("ABC-8", "2025-03-15", epic="ABC-100"),
        make_issue(
            "ABC-9",
            "2025-02-01",
            epic="ABC-200",
            transitions=[("2025-02-20", "To Do", "In Progress")],
        ),
        make_issue("ABC-10", "2025-03-01", epic="ABC-200"),
        make_issue("ABC-11", "2025-03-01", epic="ABC-300"),
        # its parent is a story, not an epic: no membership
        make_issue("ABC-12", "2025-01-15", changes=[("2025-02-01", PARENT, None, "ABC-2")]),
    ]


@pytest.fixture(scope="module")
def store(tmp_path_factory):
    s = build_store(tmp_path_factory.mktemp("growth") / "team.duckdb", growth_issues())
    yield s
    s.close()


@pytest.fixture
def run(store):
    def run_growth(*, since=None, until=None, epics=(), **filters):
        flt = compile_filter(build_filter(**filters), GOLDEN_NOW)
        window = build_window(since, until, None, GOLDEN_NOW)
        return growth.run(store, flt, window, lambda: GOLDEN_NOW, epics=epics)

    return run_growth


def by_epic(result):
    return {row["epic"]: row for row in result.rows}


def counts(row):
    return {k: row[k] for k in ("at_start", "added", "removed", "now")}


# memberships ------------------------------------------------------------------------------


def test_memberships_hold_one_row_per_stay_in_an_epic(store):
    rows = store.rows(
        "SELECT i.key, m.epic, m.joined, m.left_at FROM epic_memberships m "
        "JOIN issues i USING (issue_id) ORDER BY i.key, m.joined"
    )

    assert sorted((r["key"], r["epic"], r["joined"], r["left_at"]) for r in rows) == sorted(
        [
            ("ABC-1", "ABC-100", at("2025-01-01"), None),
            ("ABC-2", "ABC-100", at("2025-01-02"), None),
            ("ABC-3", "ABC-100", at("2025-01-20"), None),
            ("ABC-4", "ABC-100", at("2025-02-01"), None),
            ("ABC-5", "ABC-100", at("2025-01-03"), at("2025-02-10")),
            ("ABC-5", "ABC-200", at("2025-02-10"), None),
            ("ABC-6", "ABC-100", at("2025-01-04"), at("2025-03-01")),
            ("ABC-7", "ABC-100", at("2025-01-05T12:00"), at("2025-02-15")),
            ("ABC-7", "ABC-100", at("2025-03-10"), None),
            ("ABC-8", "ABC-100", at("2025-03-15"), None),
            ("ABC-9", "ABC-200", at("2025-02-01"), None),
            ("ABC-10", "ABC-200", at("2025-03-01"), None),
            ("ABC-11", "ABC-300", at("2025-03-01"), None),
        ]
    )


# growth -----------------------------------------------------------------------------------
# ABC-100 from 2025-01-06 to now (85 days): ABC-1, 2, 5, 6 and 7 are in it at the start;
# ABC-3, 4, 8 and ABC-7's return join; ABC-5, 7 and 6 leave. ABC-200 from 2025-02-20
# (40 days): ABC-5 and 9 at the start, ABC-10 joins.


def test_growth_counts_each_epic_from_its_work_start(run):
    result = run()

    assert [row["epic"] for row in result.rows] == ["ABC-100", "ABC-200"]
    assert result.rows[0] == {
        "epic": "ABC-100",
        "started": at("2025-01-06"),
        "at_start": 5,
        "added": 4,
        "removed": 3,
        "now": 6,
        "done": 1,
        "growth": pytest.approx(0.2),
        "net_per_week": pytest.approx(1 / (85 / 7)),
    }
    assert result.rows[1] == {
        "epic": "ABC-200",
        "started": at("2025-02-20"),
        "at_start": 2,
        "added": 1,
        "removed": 0,
        "now": 3,
        "done": 0,
        "growth": pytest.approx(0.5),
        "net_per_week": pytest.approx(1 / (40 / 7)),
    }


def test_an_epic_nobody_started_is_left_out_with_a_note(run):
    result = run()

    assert "ABC-300" not in by_epic(result)
    assert "1 epic not started yet, left out" in result.meta["notes"]


def test_now_is_the_issues_whose_epic_it_is_today(run, store):
    current = {
        r["epic"]: r["n"]
        for r in store.rows("SELECT epic, count(*) AS n FROM issues GROUP BY epic")
    }

    for row in run().rows:
        assert row["now"] == current[row["epic"]]
        assert row["at_start"] + row["added"] - row["removed"] == row["now"]


# ABC-4 joins ABC-100 at 2025-02-01 00:00 and ABC-6 leaves it at 2025-03-01 00:00, the
# midnight that ends --until 2025-02-28: an event at the very start counts as before it, an
# event at the very end as after it.
@pytest.mark.parametrize(
    ("since", "until"),
    [(None, None), ("2025-02-01", None), (None, "2025-02-28"), ("2025-02-01", "2025-02-28")],
)
def test_the_counts_add_up_at_the_edges_of_the_span(run, since, until):
    for row in run(since=since, until=until).rows:
        assert row["at_start"] + row["added"] - row["removed"] == row["now"], row["epic"]


def test_an_event_at_the_edge_of_the_span_counts_outside_it(run):
    assert counts(by_epic(run(since="2025-02-01"))["ABC-100"])["at_start"] == 7
    assert counts(by_epic(run(until="2025-02-28"))["ABC-100"]) == {
        "at_start": 5,
        "added": 2,
        "removed": 2,
        "now": 5,
    }


def test_since_counts_every_epic_from_that_date(run):
    rows = by_epic(run(since="2025-02-05"))

    assert counts(rows["ABC-100"]) == {"at_start": 7, "added": 2, "removed": 3, "now": 6}
    assert counts(rows["ABC-200"]) == {"at_start": 1, "added": 2, "removed": 0, "now": 3}
    assert counts(rows["ABC-300"]) == {"at_start": 0, "added": 1, "removed": 0, "now": 1}
    assert rows["ABC-300"]["growth"] is None


def test_until_ends_the_count_after_that_day(run):
    rows = by_epic(run(until="2025-03-05"))

    assert counts(rows["ABC-100"]) == {"at_start": 5, "added": 2, "removed": 3, "now": 4}


def test_filters_pick_the_member_issues(run):
    rows = by_epic(run(where="type != Bug"))

    assert counts(rows["ABC-100"]) == {"at_start": 5, "added": 3, "removed": 3, "now": 5}


def test_epic_picks_epics_by_membership(run):
    result = run(epics=["ABC-200"])

    assert [row["epic"] for row in result.rows] == ["ABC-200"]
    assert counts(result.rows[0]) == {"at_start": 2, "added": 1, "removed": 0, "now": 3}
    assert result.meta["notes"] == []


def test_meta_names_the_span_and_counts_the_issues_behind_the_rows(run):
    assert run().meta["counts"]["issues"] == 10  # ABC-1 to ABC-10
    assert run().meta["span"] == "since work started"
    assert run(since="2025-02-05").meta["span"] == "since 2025-02-05"
    assert run(until="2025-03-05").meta["span"] == "since work started through 2025-03-05"
    assert run().meta["window"] is None


def test_a_since_after_the_end_is_an_error(run):
    with pytest.raises(GrowthError):
        run(since="2025-03-10", until="2025-03-05")


# the command ------------------------------------------------------------------------------


@pytest.fixture
def growth_env(monkeypatch):
    config.save_profile(golden_profile(), config.config_path())
    build_store(config.store_path("team"), growth_issues()).close()
    monkeypatch.setattr(clock, "now", lambda: GOLDEN_NOW)


def test_growth_prints_a_titled_table(cli, growth_env):
    result = cli("growth")

    assert result.exit_code == 0, result.output
    lines = result.stdout.splitlines()
    assert lines[0] == "Scope growth (issues, since work started)"
    assert "1 epic not started yet, left out" in lines
    assert "How to use: jirastat growth help" in lines
    assert "Terms: jirastat help metrics" in lines


def test_growth_json_holds_one_row_per_epic(cli, growth_env):
    result = cli("growth", "--json")

    assert result.exit_code == 0, result.output
    payload = json.loads(result.stdout)
    assert [row["epic"] for row in payload["data"]] == ["ABC-100", "ABC-200"]
    assert payload["data"][0]["started"] == "2025-01-06T00:00:00+00:00"
    assert payload["data"][0]["growth"] == pytest.approx(0.2)
    assert payload["meta"]["span"] == "since work started"


def test_growth_since_names_the_date_in_the_title(cli, growth_env):
    result = cli("growth", "--since", "2025-02-05")

    assert result.stdout.splitlines()[0] == "Scope growth (issues, since 2025-02-05)"


def test_growth_epic_flag_picks_the_epic(cli, growth_env):
    payload = json.loads(cli("growth", "--epic", "ABC-200", "--json").stdout)

    assert [row["epic"] for row in payload["data"]] == ["ABC-200"]


def test_growth_help_offers_filters_and_a_span_but_no_grouping(cli):
    text = cli("growth", "--help").stdout

    for option in ["--epic", "--since", "--until", "--where", "--filter", "--type", "--label"]:
        assert option in text
    assert "--group-by" not in text
    assert "--by " not in text
