import pytest
import respx

from jirastat.config import Profile
from jirastat.jira.client import JiraClient, JiraError
from jirastat.store import Store
from jirastat.sync import run_sync

from fixtures import SITE, STATUSES, FakeJira, at, make_issue

FIRST_RUN = at("2025-01-10T12:00")
SECOND_RUN = at("2025-01-11T09:00")


def profile(jql="project = ABC", **overrides):
    return Profile(name="team", site=SITE, email="you@example.com", jql=jql, **overrides)


def issues():
    return [
        make_issue("ABC-1", "2025-01-02", transitions=[("2025-01-03", "To Do", "In Progress")]),
        make_issue(
            "ABC-2",
            "2025-01-02",
            transitions=[
                ("2025-01-04", "To Do", "In Progress"),
                ("2025-01-06", "In Progress", "Done"),
            ],
        ),
        make_issue("ABC-3", "2025-01-05"),
    ]


@pytest.fixture
def jira():
    fake = FakeJira(issues(), timezone="Europe/Amsterdam")
    with respx.mock(assert_all_called=False) as router:
        fake.install(router)
        yield fake


@pytest.fixture
def store(tmp_path):
    with Store(tmp_path / "team.duckdb") as s:
        yield s


@pytest.fixture
def client():
    with JiraClient(SITE, "you@example.com", "token", sleep=lambda _: None) as c:
        yield c


def sync(store, client, when, prof=None, **kwargs):
    return run_sync(store, client, prof or profile(), clock=lambda: when, **kwargs)


def stored_keys(store):
    return sorted(r["key"] for r in store.rows("SELECT key FROM raw_issues"))


def history_ids(store, issue_id):
    rows = store.rows(
        "SELECT history_id FROM raw_changelogs WHERE issue_id = $1 ORDER BY history_id", [issue_id]
    )
    return [r["history_id"] for r in rows]


def state(store):
    return store.rows("SELECT * FROM sync_state")[0]


def test_first_run_is_full(store, client, jira):
    report = sync(store, client, FIRST_RUN)

    assert report.full is True
    assert report.fetched == 3
    assert report.changelogs == 3
    assert report.total == 3
    assert [s["jql"] for s in jira.searches] == ["project = ABC"]
    assert stored_keys(store) == ["ABC-1", "ABC-2", "ABC-3"]
    assert history_ids(store, "10002") == [h["id"] for h in jira.issues["ABC-2"].histories]


def progress_log(store, client, when):
    seen = []
    sync(store, client, when, progress=lambda label, done, total: seen.append((label, done, total)))
    phases = [label for n, (label, _, _) in enumerate(seen) if n == 0 or seen[n - 1][0] != label]
    last = {label: (done, total) for label, done, total in seen}
    return phases, last


def test_full_sync_reports_progress_on_issues_then_changelogs(store, client, jira):
    phases, last = progress_log(store, client, FIRST_RUN)

    assert phases == ["issues", "changelogs"]
    assert last == {"issues": (3, None), "changelogs": (3, 3)}


def test_incremental_sync_also_reports_the_scope_check(store, client, jira):
    sync(store, client, FIRST_RUN)
    jira.changed = {"ABC-2"}

    phases, last = progress_log(store, client, SECOND_RUN)

    assert phases == ["issues", "changelogs", "in scope"]
    assert last == {"issues": (1, None), "changelogs": (1, 1), "in scope": (3, None)}


def test_state_records_start_time_timezone_and_source(store, client, jira):
    sync(store, client, FIRST_RUN)

    row = state(store)
    assert row["last_sync_started"] == FIRST_RUN
    assert row["jira_timezone"] == "Europe/Amsterdam"
    assert row["changelog_source"] == "bulk"


def test_incremental_query_overlaps_five_minutes_in_jira_timezone(store, client, jira):
    sync(store, client, FIRST_RUN)
    jira.searches.clear()

    report = sync(store, client, SECOND_RUN)

    assert report.full is False
    incremental, reconcile = jira.searches
    assert incremental["jql"] == '(project = ABC) AND updated >= "2025-01-10 12:55"'
    assert reconcile == {
        "jql": "project = ABC",
        "fields": ["id"],
        "maxResults": reconcile["maxResults"],
    }


def test_trailing_order_by_is_stripped(store, client, jira):
    ordered = profile(jql="project = ABC ORDER BY created DESC")
    sync(store, client, FIRST_RUN, ordered)
    report = sync(store, client, SECOND_RUN, ordered)

    assert jira.searches[0]["jql"] == "project = ABC"
    assert report.full is False
    assert jira.searches[1]["jql"].startswith("(project = ABC) AND updated >=")


def test_changed_jql_triggers_full_resync(store, client, jira):
    sync(store, client, FIRST_RUN)
    jira.searches.clear()
    jira.set_issues([make_issue("XYZ-7", "2025-01-08")])

    report = sync(store, client, SECOND_RUN, profile(jql="project = XYZ"))

    assert report.full is True
    assert [s["jql"] for s in jira.searches] == ["project = XYZ"]
    assert stored_keys(store) == ["XYZ-7"]
    assert report.removed == 3


def test_full_flag_forces_full_resync(store, client, jira):
    sync(store, client, FIRST_RUN)
    jira.searches.clear()

    report = sync(store, client, SECOND_RUN, full=True)

    assert report.full is True
    assert [s["jql"] for s in jira.searches] == ["project = ABC"]


def test_incremental_sync_replaces_changelogs_of_updated_issues(store, client, jira):
    sync(store, client, FIRST_RUN)
    old_ids = history_ids(store, "10001")
    updated = make_issue(
        "ABC-1",
        "2025-01-02",
        transitions=[("2025-01-03", "To Do", "In Progress"), ("2025-01-11", "In Progress", "Done")],
        changes=[("2025-01-10T20:00", "assignee", None, "Dev Two")],
    )
    jira.set_issues([updated, *[i for i in issues() if i.key != "ABC-1"]])
    jira.changed = {"ABC-1"}

    report = sync(store, client, SECOND_RUN)

    assert report.fetched == 1
    assert history_ids(store, "10001") == [h["id"] for h in updated.histories]
    assert history_ids(store, "10001") != old_ids
    assert history_ids(store, "10002") == [h["id"] for h in jira.issues["ABC-2"].histories]
    status = store.rows(
        "SELECT json->>'$.fields.status.name' AS status FROM raw_issues WHERE key = 'ABC-1'"
    )
    assert status == [{"status": "Done"}]


def test_scope_reconciliation_deletes_and_reports_missing_issues(store, client, jira):
    sync(store, client, FIRST_RUN)
    jira.set_issues([i for i in issues() if i.key != "ABC-2"])
    jira.changed = set()

    report = sync(store, client, SECOND_RUN)

    assert report.removed == 1
    assert report.total == 2
    assert stored_keys(store) == ["ABC-1", "ABC-3"]
    assert history_ids(store, "10002") == []


def test_failed_sync_leaves_previous_state_untouched(store, client, jira):
    sync(store, client, FIRST_RUN)
    before = state(store)
    jira.set_issues([*issues(), make_issue("ABC-4", "2025-01-10")])
    jira.bulk_status = 500

    with pytest.raises(JiraError):
        sync(store, client, SECOND_RUN)

    assert state(store) == before
    assert stored_keys(store) == ["ABC-1", "ABC-2", "ABC-3"]


def test_per_issue_source_on_request(store, client, jira):
    report = sync(store, client, FIRST_RUN, changelog_source="per-issue")

    assert report.changelogs == 3
    assert jira.per_issue_route.call_count == 3
    assert jira.bulk_route.call_count == 0
    assert state(store)["changelog_source"] == "per-issue"


def test_profile_changelog_source_is_the_default(store, client, jira):
    sync(store, client, FIRST_RUN, profile(changelog_source="per-issue"))

    assert jira.per_issue_route.call_count == 3
    assert jira.bulk_route.call_count == 0


def test_sync_refreshes_statuses(store, client, jira):
    sync(store, client, FIRST_RUN)

    rows = store.rows("SELECT name, category_key FROM statuses ORDER BY name")
    assert {r["name"]: r["category_key"] for r in rows} == {
        name: category for name, (_, category) in STATUSES.items()
    }
