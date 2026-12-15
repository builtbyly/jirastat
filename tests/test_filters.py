from datetime import timedelta

import pytest

from jirastat.filters.compile import Params, compile_filter
from jirastat.filters.fields import FIELDS, FilterError
from jirastat.filters.options import Window, build_filter, build_window
from jirastat.filters.parser import And, Compare, Empty, In, Not, Or, format_expr, parse

from fixtures import GOLDEN_NOW, at, build_store


@pytest.fixture(scope="module")
def store(tmp_path_factory):
    s = build_store(tmp_path_factory.mktemp("filters") / "team.duckdb")
    yield s
    s.close()


def select_keys(store, expr):
    flt = compile_filter(parse(expr) if isinstance(expr, str) else expr, GOLDEN_NOW)
    params = Params(flt.params)
    now = params.add(GOLDEN_NOW)
    rows = store.rows(f"SELECT key FROM issue_view({now}) WHERE {flt.sql}", params.values)
    return sorted((r["key"] for r in rows), key=lambda k: int(k.split("-")[1]))


@pytest.mark.parametrize("op", ["=", "!=", "<", "<=", ">", ">="])
def test_parses_each_comparison_operator(op):
    assert parse(f"reopens {op} 2") == Compare("reopens", op, "2")


def test_parses_in_and_has():
    assert parse('type in (Bug, "User Story")') == In("type", ("Bug", "User Story"))
    assert parse("labels has security-auto") == Compare("labels", "has", "security-auto")


def test_and_binds_tighter_than_or_and_not_tighter_than_and():
    a, b, c = Compare("a", "=", "1"), Compare("b", "=", "2"), Compare("c", "=", "3")

    assert parse("a = 1 or b = 2 and c = 3") == Or((a, And((b, c))))
    assert parse("not a = 1 and b = 2") == And((Not(a), b))
    assert parse("(a = 1 or b = 2) and c = 3") == And((Or((a, b)), c))
    assert parse("A = 1 AND NOT b = 2") == And((Compare("A", "=", "1"), Not(b)))


def test_quoted_values_keep_spaces_and_keywords():
    assert parse('status = "In Progress"') == Compare("status", "=", "In Progress")
    assert parse("status = 'and'") == Compare("status", "=", "and")


@pytest.mark.parametrize("text", ["type =", "type in (a,", "(type = a", "type = a b", "", "and"])
def test_syntax_errors_raise(text):
    with pytest.raises(FilterError):
        parse(text)


def test_parses_is_empty_and_is_not_empty():
    assert parse("resolved is empty") == Empty("resolved")
    assert parse("epic IS NOT EMPTY") == Not(Empty("epic"))
    assert parse('labels has "empty"') == Compare("labels", "has", "empty")


@pytest.mark.parametrize("text", ["resolved is", "resolved is full", "resolved is not"])
def test_is_needs_empty_or_not_empty(text):
    with pytest.raises(FilterError, match="is empty"):
        parse(text)


def test_format_round_trips():
    expr = parse(
        'not (type in (Bug, "User Story") or labels has x) and created >= -30d'
        " and epic is not empty and resolved is empty"
    )

    assert parse(format_expr(expr)) == expr


@pytest.mark.parametrize(
    "expr, keys",
    [
        ("labels has frontend", ["ABC-4", "ABC-5", "ABC-6"]),
        ("not labels has backend", ["ABC-1", "ABC-4", "ABC-6", "ABC-7", "ABC-8", "ABC-10"]),
        ("type = bug", ["ABC-3", "ABC-6"]),
        ("type in (Task, Bug)", ["ABC-1", "ABC-3", "ABC-6", "ABC-7", "ABC-9"]),
        ("type not in (Task, Bug)", ["ABC-2", "ABC-4", "ABC-5", "ABC-8", "ABC-10"]),
        (
            "epic != ABC-100",
            ["ABC-1", "ABC-3", "ABC-5", "ABC-6", "ABC-7", "ABC-8", "ABC-9", "ABC-10"],
        ),
        ('status = "In Progress"', ["ABC-6", "ABC-9", "ABC-10"]),
        ("cycle_time >= 9d", ["ABC-3", "ABC-5", "ABC-8"]),
        ("cycle_time < 1w and cycle_time > 12h", ["ABC-2"]),
        ("lead_time = 240h", ["ABC-1", "ABC-2"]),
        ("resolved >= 2025-03-01", ["ABC-4", "ABC-5"]),
        ("created >= -14d", ["ABC-7", "ABC-9", "ABC-10"]),
        ("age > 8d", ["ABC-6", "ABC-9"]),
        ("reopens > 0 or back_transitions > 0", ["ABC-3", "ABC-4", "ABC-5"]),
        ("flow_efficiency >= 0.6", ["ABC-4", "ABC-5", "ABC-8"]),
        ("epic is not empty", ["ABC-2", "ABC-4"]),
        (
            "epic is empty",
            ["ABC-1", "ABC-3", "ABC-5", "ABC-6", "ABC-7", "ABC-8", "ABC-9", "ABC-10"],
        ),
        ("labels is empty", ["ABC-1", "ABC-7", "ABC-8", "ABC-10"]),
        ("labels is not empty and not labels has backend", ["ABC-4", "ABC-6"]),
        (
            "(type = Story or type = Bug) and not labels has backend",
            ["ABC-4", "ABC-6", "ABC-8", "ABC-10"],
        ),
    ],
)
def test_filters_select_the_expected_issues(store, expr, keys):
    assert select_keys(store, expr) == keys


@pytest.mark.parametrize("field", ["resolved", "assignee", "cycle_time"])
def test_is_empty_matches_what_the_store_holds_as_missing(store, field):
    missing = store.rows(f"SELECT key FROM issue_view($1) WHERE {field} IS NULL", [GOLDEN_NOW])
    expected = sorted((r["key"] for r in missing), key=lambda k: int(k.split("-")[1]))

    assert expected  # the golden dataset has issues without each of these
    assert select_keys(store, f"{field} is empty") == expected
    assert set(select_keys(store, f"{field} is not empty")).isdisjoint(expected)


def test_unknown_field_lists_every_field():
    with pytest.raises(FilterError) as excinfo:
        compile_filter(parse("colour = red"), GOLDEN_NOW)

    for name in FIELDS:
        assert name in str(excinfo.value)


@pytest.mark.parametrize(
    "expr, field",
    [
        ("type has x", "type"),
        ("labels = x", "labels"),
        ("cycle_time > 2025-01-01", "cycle_time"),
        ("created > 3d", "created"),
        ("reopens > many", "reopens"),
        ("created in (2025-01-01)", "created"),
    ],
)
def test_type_mismatch_names_the_field(expr, field):
    with pytest.raises(FilterError, match=field):
        compile_filter(parse(expr), GOLDEN_NOW)


def test_values_travel_as_parameters(store):
    hostile = "x'; DROP TABLE issues; --"
    flt = compile_filter(Compare("status", "=", hostile), GOLDEN_NOW)

    assert "DROP" not in flt.sql
    assert flt.params == [hostile.lower()]
    assert select_keys(store, Compare("status", "=", hostile)) == []
    assert store.scalar("SELECT count(*) FROM issues") == 10


def test_relative_dates_and_durations_become_parameters():
    flt = compile_filter(parse("created >= -2w and cycle_time > 36h"), GOLDEN_NOW)

    assert flt.params == [GOLDEN_NOW - timedelta(days=14), 1.5]


def test_empty_filter_compiles_to_true():
    flt = compile_filter(None, GOLDEN_NOW)

    assert (flt.sql, flt.params, flt.text) == ("TRUE", [], "")


def test_flags_and_repeated_named_filters_join_with_and(store):
    expr = build_filter(
        types=["Bug"],
        labels=["frontend"],
        filter_names=["recent", "quiet"],
        named_filters={
            "recent": "created >= -60d",
            "quiet": "not labels has backend",
            "x": "reopens > 0",
        },
    )

    assert format_expr(expr) == (
        "type = Bug and labels has frontend and created >= -60d and not labels has backend"
    )
    assert select_keys(store, expr) == ["ABC-6"]


def test_flag_lists_and_exclusions(store):
    expr = build_filter(
        types=["Story", "Bug"],
        exclude_labels=["backend"],
        where="cycle_time > 0",
        epics=["ABC-100"],
    )

    assert format_expr(expr) == (
        "type in (Story, Bug) and not labels has backend and epic = ABC-100 and cycle_time > 0"
    )
    assert select_keys(store, expr) == ["ABC-4"]


def test_assignee_flag(store):
    assert select_keys(store, build_filter(assignees=["Dev One", "Dev Two"])) == ["ABC-2", "ABC-6"]


def test_no_flags_means_no_filter():
    assert build_filter() is None


def test_unknown_named_filter_lists_defined_ones():
    with pytest.raises(FilterError, match="recent"):
        build_filter(filter_names=["missing"], named_filters={"recent": "created >= -60d"})


def test_named_filters_may_not_use_assignee():
    with pytest.raises(FilterError, match="assignee"):
        build_filter(filter_names=["mine"], named_filters={"mine": 'assignee = "Dev One"'})


def test_window_parses_dates_and_relative_dates():
    window = build_window("2025-01-01", "-1d", "created", GOLDEN_NOW)

    assert window == Window(at("2025-01-01"), GOLDEN_NOW - timedelta(days=1), "created")
    assert window.through is None
    assert build_window(None, None, None, GOLDEN_NOW) == Window()


def test_an_until_date_counts_through_that_day():
    window = build_window(None, "2025-02-11", None, GOLDEN_NOW)

    assert (window.until, window.through) == (at("2025-02-12"), at("2025-02-11"))


@pytest.mark.parametrize("since, by", [("yesterday", None), ("2025-01-01", "closed")])
def test_window_rejects_bad_input(since, by):
    with pytest.raises(FilterError):
        build_window(since, None, by, GOLDEN_NOW)


def test_not_in_reads_as_sql_spells_it():
    assert parse("status not in (Backlog, Triaged)") == Not(In("status", ("Backlog", "Triaged")))
    assert format_expr(parse("status not in (Backlog, Triaged)")) == (
        "status not in (Backlog, Triaged)"
    )
