import pytest
import respx

from jirastat import derive

from fixtures import (
    GOLDEN_NOW,
    GOLDEN_STAGES,
    at,
    build_store,
    golden_issues,
    golden_profile,
    make_issue,
)


@pytest.fixture
def store(tmp_path):
    s = build_store(tmp_path / "team.duckdb")
    yield s
    s.close()


def by_key(store, sql, params=None):
    return {r.pop("key"): r for r in store.rows(sql, params)}


def metrics(store):
    return by_key(
        store,
        "SELECT i.key, m.* EXCLUDE (issue_id) FROM issue_metrics m JOIN issues i USING (issue_id)",
    )


def intervals(store, key):
    return [
        (r["status"], r["stage"], r["started"], r["ended"])
        for r in store.rows(
            "SELECT s.* FROM status_intervals s JOIN issues i USING (issue_id) "
            "WHERE i.key = $1 ORDER BY s.started",
            [key],
        )
    ]


def test_stage_comes_from_category_unless_overridden(store):
    stages = {
        r["status"]: r["stage"] for r in store.rows("SELECT status, stage FROM status_intervals")
    }

    assert stages == {"To Do": "queue", "In Progress": "active", "Blocked": "queue", "Done": "done"}


def test_issue_columns(store):
    issues = by_key(store, "SELECT * EXCLUDE (issue_id) FROM issues")

    assert issues["ABC-2"] == {
        "type": "Story",
        "summary": "Summary of ABC-2",
        "status": "Done",
        "stage": "done",
        "assignee": "Dev Two",
        "epic": "ABC-100",
        "created": at("2025-01-10"),
        "resolved": at("2025-01-20"),
        "updated": at("2025-01-20"),
    }
    assert issues["ABC-6"]["stage"] == "active"
    assert issues["ABC-6"]["resolved"] is None
    assert issues["ABC-7"]["status"] == "To Do"
    assert issues["ABC-7"]["epic"] is None


def test_labels(store):
    rows = store.rows(
        "SELECT i.key, l.label FROM issue_labels l JOIN issues i USING (issue_id) ORDER BY 1, 2"
    )
    labels = {}
    for r in rows:
        labels.setdefault(r["key"], []).append(r["label"])

    assert labels["ABC-5"] == ["backend", "frontend"]
    assert "ABC-1" not in labels


def test_transitions(store):
    rows = store.rows(
        "SELECT t.* EXCLUDE (issue_id) FROM transitions t JOIN issues i USING (issue_id) "
        "WHERE i.key = 'ABC-3' ORDER BY t.\"at\""
    )

    assert [tuple(r.values()) for r in rows] == [
        (at("2025-02-03"), "To Do", "In Progress", "queue", "active", "Dev One"),
        (at("2025-02-05"), "In Progress", "Done", "active", "done", "Dev One"),
        (at("2025-02-10"), "Done", "In Progress", "done", "active", "Dev One"),
        (at("2025-02-12"), "In Progress", "Done", "active", "done", "Dev One"),
    ]


def test_field_changes_hold_every_item(store):
    rows = store.rows(
        "SELECT f.* EXCLUDE (issue_id, history_id) FROM field_changes f "
        "JOIN issues i USING (issue_id) WHERE i.key = 'ABC-2' ORDER BY f.\"at\""
    )

    assert rows[0] == {
        "at": at("2025-01-12"),
        "field": "assignee",
        "field_id": "assignee",
        "from_value": None,
        "from_string": None,
        "to_value": None,
        "to_string": "Dev Two",
        "author": "Dev One",
    }
    assert [(r["field"], r["from_value"], r["to_value"]) for r in rows[1:]] == [
        ("status", "1", "3"),
        ("status", "3", "10"),
    ]


def test_status_intervals_start_at_created_and_chain(store):
    assert intervals(store, "ABC-3") == [
        ("To Do", "queue", at("2025-02-01"), at("2025-02-03")),
        ("In Progress", "active", at("2025-02-03"), at("2025-02-05")),
        ("Done", "done", at("2025-02-05"), at("2025-02-10")),
        ("In Progress", "active", at("2025-02-10"), at("2025-02-12")),
        ("Done", "done", at("2025-02-12"), None),
    ]


def test_issue_without_transitions_has_one_open_interval(store):
    assert intervals(store, "ABC-7") == [("To Do", "queue", at("2025-03-20"), None)]


EXPECTED_METRICS = {
    # key: (first_active_at, last_done_at, cycle, lead, active, wait, reopens, back_transitions)
    "ABC-1": (None, "2025-02-11", None, 10, 0, 10, 0, 0),
    "ABC-2": ("2025-01-15", "2025-01-20", 5, 10, 5, 5, 0, 0),
    "ABC-3": ("2025-02-03", "2025-02-12", 9, 11, 4, 7, 1, 0),
    "ABC-4": ("2025-03-02", "2025-03-10", 8, 9, 6, 3, 0, 1),
    "ABC-5": ("2025-03-05", "2025-03-15", 10, 12, 8, 4, 0, 1),
    "ABC-6": ("2025-03-02", None, None, None, None, None, 0, 0),
    "ABC-7": (None, None, None, None, None, None, 0, 0),
    "ABC-8": ("2024-09-02", "2024-09-12", 10, 11, 10, 1, 0, 0),
    "ABC-9": ("2025-03-23", None, None, None, None, None, 0, 0),
    "ABC-10": ("2025-03-30", None, None, None, None, None, 0, 0),
}


@pytest.mark.parametrize("key", EXPECTED_METRICS)
def test_issue_metrics(store, key):
    first_active, last_done, cycle, lead, active, wait, reopens, back = EXPECTED_METRICS[key]
    row = metrics(store)[key]

    assert row["first_active_at"] == (at(first_active) if first_active else None)
    assert row["last_done_at"] == (at(last_done) if last_done else None)
    assert row["cycle_time"] == cycle
    assert row["lead_time"] == lead
    assert row["active_time"] == active
    assert row["wait_time"] == wait
    assert row["flow_efficiency"] == (pytest.approx(active / lead) if lead else None)
    assert row["reopens"] == reopens
    assert row["back_transitions"] == back


def test_wait_plus_active_equals_lead(store):
    for row in metrics(store).values():
        if row["lead_time"] is not None:
            assert row["wait_time"] + row["active_time"] == pytest.approx(row["lead_time"])


def test_done_to_done_move_keeps_the_first_done_entry(tmp_path):
    issue = make_issue(
        "XYZ-1",
        "2025-01-01",
        transitions=[
            ("2025-01-02", "To Do", "In Progress"),
            ("2025-01-05", "In Progress", "Done"),
            ("2025-01-09", "Done", "Closed"),
        ],
    )
    with build_store(tmp_path / "s.duckdb", [issue]) as store:
        row = metrics(store)["XYZ-1"]
        resolved = store.scalar("SELECT resolved FROM issues")

    assert row["last_done_at"] == at("2025-01-05")
    assert resolved == at("2025-01-05")
    assert row["cycle_time"] == 3


def test_initial_status_counts_from_created(tmp_path):
    issue = make_issue("XYZ-2", "2025-01-01", transitions=[("2025-01-04", "In Progress", "Done")])
    with build_store(tmp_path / "s.duckdb", [issue]) as store:
        row = metrics(store)["XYZ-2"]

    assert row["first_active_at"] == at("2025-01-01")
    assert row["cycle_time"] == 3


def test_issue_view_adds_labels_and_age(store):
    rows = by_key(store, "SELECT key, labels, age, cycle_time FROM issue_view($1)", [GOLDEN_NOW])

    assert rows["ABC-5"]["labels"] == ["backend", "frontend"]
    assert rows["ABC-1"]["labels"] == []
    assert rows["ABC-6"]["age"] == 30
    assert rows["ABC-9"]["age"] == 9
    assert rows["ABC-7"]["age"] is None
    assert rows["ABC-2"]["age"] is None


def test_rederive_when_stage_overrides_change_without_network(store):
    with respx.mock(assert_all_mocked=True, assert_all_called=False):
        rebuilt = derive.ensure_current(store, {})

    row = metrics(store)["ABC-5"]
    assert rebuilt is True
    assert (row["active_time"], row["wait_time"], row["back_transitions"]) == (10, 2, 0)


def test_rederive_skipped_when_stages_unchanged(store):
    assert derive.ensure_current(store, GOLDEN_STAGES) is False


def test_rederive_matches_overrides_case_insensitively(store):
    derive.ensure_current(store, {})
    derive.ensure_current(store, {"BLOCKED": "queue"})

    assert metrics(store)["ABC-5"]["back_transitions"] == 1


def test_sync_keeps_derived_tables_in_step_with_scope(tmp_path):
    path = tmp_path / "team.duckdb"
    build_store(path).close()
    remaining = [i for i in golden_issues() if i.key != "ABC-3"]

    with build_store(path, remaining, golden_profile(), synced_at=at("2025-04-02")) as store:
        keys = {r["key"] for r in store.rows("SELECT key FROM issues")}
        orphans = store.scalar(
            "SELECT count(*) FROM status_intervals "
            "WHERE issue_id NOT IN (SELECT issue_id FROM issues)"
        )

    assert "ABC-3" not in keys
    assert orphans == 0


def test_status_names_jira_sends_html_escaped_read_plain(tmp_path):
    # Jira sends some status names escaped: "Discovery &amp; Validation".
    issue = make_issue("XYZ-3", "2025-01-01", transitions=[("2025-01-02", "To Do", "In Progress")])
    escaped = "Discovery &amp; Validation"
    issue.json["fields"]["status"]["name"] = escaped
    issue.histories[0]["items"][0]["toString"] = escaped
    with build_store(tmp_path / "s.duckdb", [issue]) as store:
        status = store.scalar("SELECT status FROM issues")
        moved_to = store.scalar("SELECT to_status FROM transitions")
        derive.ensure_current(store, {"Discovery & Validation": "queue"})
        stage = store.scalar("SELECT stage FROM issues")

    assert status == moved_to == "Discovery & Validation"
    assert stage == "queue"
