import hashlib
import json

from jirastat.store import DERIVED_ISSUE_TABLES, Store

DERIVE_VERSION = 3

CATEGORY_STAGES = {"new": "queue", "indeterminate": "active", "done": "done"}
FALLBACK_STAGE = "queue"
STATUS_ITEMS = "coalesce(field_id, field) = 'status'"
# Jira records a move between parents under this field, with the parent keys as strings.
PARENT_ITEMS = "field = 'IssueParentAssociation'"

DERIVE_SQL = [
    """
    CREATE OR REPLACE TEMP MACRO days_between(a, b) AS
        date_diff('microsecond', a, b) / 86400000000.0
    """,
    # Jira sends some names HTML-escaped, such as "Discovery &amp; Validation". &amp; goes
    # last, so "&amp;lt;" reads "&lt;" as typed.
    """
    CREATE OR REPLACE TEMP MACRO plain(s) AS replace(replace(replace(replace(replace(
        s, '&lt;', '<'), '&gt;', '>'), '&quot;', '"'), '&#39;', ''''), '&amp;', '&')
    """,
    f"""
    CREATE OR REPLACE TEMP MACRO stage_of(sid, sname) AS coalesce(
        (SELECT o.stage FROM stage_overrides o WHERE o.name = lower(sname)),
        CASE coalesce(
            (SELECT s.category_key FROM statuses s WHERE s.status_id = sid),
            (SELECT any_value(s.category_key) FROM statuses s
                WHERE lower(plain(s.name)) = lower(sname))
        )
            {" ".join(f"WHEN '{k}' THEN '{v}'" for k, v in CATEGORY_STAGES.items())}
            ELSE '{FALLBACK_STAGE}'
        END
    )
    """,
    """
    CREATE OR REPLACE TEMP TABLE issue_base AS
    SELECT
        issue_id,
        key,
        json->>'$.fields.issuetype.name' AS type,
        json->>'$.fields.summary' AS summary,
        json->>'$.fields.status.id' AS status_id,
        plain(json->>'$.fields.status.name') AS status,
        stage_of(json->>'$.fields.status.id', plain(json->>'$.fields.status.name')) AS stage,
        json->>'$.fields.assignee.displayName' AS assignee,
        CASE WHEN json->>'$.fields.parent.fields.issuetype.name' = 'Epic'
            THEN json->>'$.fields.parent.key' END AS epic,
        (json->>'$.fields.created')::TIMESTAMPTZ AS created,
        updated
    FROM raw_issues
    """,
    """
    INSERT INTO issue_labels
    SELECT issue_id, unnest(from_json(json->'$.fields.labels', '["VARCHAR"]'))
    FROM raw_issues
    """,
    """
    INSERT INTO field_changes
    SELECT
        c.issue_id,
        c.history_id,
        c.created,
        item->>'field',
        item->>'fieldId',
        item->>'from',
        plain(item->>'fromString'),
        item->>'to',
        plain(item->>'toString'),
        c.json->'author'->>'displayName'
    FROM raw_changelogs c, unnest(json_extract(c.json, '$.items[*]')) AS t(item)
    """,
    f"""
    INSERT INTO transitions
    SELECT
        issue_id,
        "at",
        from_string,
        to_string,
        stage_of(from_value, from_string),
        stage_of(to_value, to_string),
        author
    FROM field_changes
    WHERE {STATUS_ITEMS}
    """,
    f"""
    INSERT INTO status_intervals
    WITH changes AS (
        SELECT *, row_number() OVER (PARTITION BY issue_id ORDER BY "at", history_id) AS seq
        FROM field_changes
        WHERE {STATUS_ITEMS}
    ),
    starts AS (
        SELECT
            b.issue_id,
            b.created AS started,
            0 AS seq,
            coalesce(c.from_value, b.status_id) AS status_id,
            coalesce(c.from_string, b.status) AS status
        FROM issue_base b
        LEFT JOIN changes c ON c.issue_id = b.issue_id AND c.seq = 1
        UNION ALL
        SELECT issue_id, "at", seq, to_value, to_string FROM changes
    )
    SELECT
        issue_id,
        status,
        stage_of(status_id, status),
        started,
        lead(started) OVER (PARTITION BY issue_id ORDER BY started, seq)
    FROM starts
    """,
    """
    INSERT INTO issue_metrics
    WITH stage_runs AS (
        SELECT
            *,
            lag(stage) OVER (PARTITION BY issue_id ORDER BY started, ended NULLS LAST) AS prev_stage
        FROM status_intervals
    ),
    entries AS (
        SELECT
            issue_id,
            min(started) FILTER (WHERE stage = 'active') AS first_active_at,
            max(started) FILTER (WHERE stage = 'done') AS last_done_entry
        FROM stage_runs
        WHERE prev_stage IS DISTINCT FROM stage
        GROUP BY issue_id
    ),
    marks AS (
        SELECT
            b.issue_id,
            b.created,
            e.first_active_at,
            CASE WHEN b.stage = 'done' THEN e.last_done_entry END AS last_done_at
        FROM issue_base b
        LEFT JOIN entries e USING (issue_id)
    ),
    active AS (
        SELECT m.issue_id, sum(days_between(i.started, least(i.ended, m.last_done_at))) AS days
        FROM marks m
        JOIN status_intervals i USING (issue_id)
        WHERE i.stage = 'active' AND i.started < m.last_done_at
        GROUP BY m.issue_id
    ),
    moves AS (
        SELECT
            issue_id,
            count(*) FILTER (WHERE from_stage = 'done' AND to_stage <> 'done') AS reopens,
            count(*) FILTER (WHERE from_stage = 'active' AND to_stage = 'queue') AS back_transitions
        FROM transitions
        GROUP BY issue_id
    ),
    spans AS (
        SELECT
            m.issue_id,
            m.first_active_at,
            m.last_done_at,
            days_between(m.first_active_at, m.last_done_at) AS cycle_time,
            days_between(m.created, m.last_done_at) AS lead_time,
            CASE WHEN m.last_done_at IS NOT NULL THEN coalesce(a.days, 0) END AS active_time,
            coalesce(v.reopens, 0) AS reopens,
            coalesce(v.back_transitions, 0) AS back_transitions
        FROM marks m
        LEFT JOIN active a USING (issue_id)
        LEFT JOIN moves v USING (issue_id)
    )
    SELECT
        issue_id,
        first_active_at,
        last_done_at,
        cycle_time,
        lead_time,
        active_time,
        lead_time - active_time,
        CASE WHEN lead_time > 0 THEN active_time / lead_time END,
        reopens,
        back_transitions
    FROM spans
    """,
    # One row per stay in an epic. An issue that moved started under the parent its first
    # move left, which may be none; a parent is an epic when it is some issue's current
    # epic or a synced Epic.
    f"""
    INSERT INTO epic_memberships
    WITH moves AS (
        SELECT *, row_number() OVER (PARTITION BY issue_id ORDER BY "at", history_id) AS seq
        FROM field_changes
        WHERE {PARENT_ITEMS}
    ),
    stays AS (
        SELECT
            b.issue_id,
            CASE WHEN m.issue_id IS NULL THEN b.epic ELSE m.from_string END AS epic,
            b.created AS joined,
            0 AS seq
        FROM issue_base b
        LEFT JOIN moves m ON m.issue_id = b.issue_id AND m.seq = 1
        UNION ALL
        SELECT issue_id, to_string, "at", seq FROM moves
    ),
    spans AS (
        SELECT *, lead(joined) OVER (PARTITION BY issue_id ORDER BY seq) AS left_at FROM stays
    )
    SELECT issue_id, epic, joined, left_at
    FROM spans
    WHERE epic IN (
        SELECT b.epic FROM issue_base b WHERE b.epic IS NOT NULL
        UNION
        SELECT b.key FROM issue_base b WHERE b.type = 'Epic'
    )
    """,
    """
    INSERT INTO issues
    SELECT
        b.issue_id, b.key, b.type, b.summary, b.status, b.stage, b.assignee, b.epic,
        b.created, m.last_done_at, b.updated
    FROM issue_base b
    LEFT JOIN issue_metrics m USING (issue_id)
    """,
]


def default_stage(category_key: str | None) -> str:
    return CATEGORY_STAGES.get(category_key or "", FALLBACK_STAGE)


def _overrides(stages: dict[str, str]) -> dict[str, str]:
    return {status.lower(): stage for status, stage in sorted(stages.items())}


def derive_hash(stages: dict[str, str]) -> str:
    payload = json.dumps({"stages": _overrides(stages), "version": DERIVE_VERSION}, sort_keys=True)
    return hashlib.sha256(payload.encode()).hexdigest()


def rebuild(store: Store, stages: dict[str, str]) -> None:
    with store.transaction():
        store.execute("CREATE OR REPLACE TEMP TABLE stage_overrides (name VARCHAR, stage VARCHAR)")
        store.insert("stage_overrides", ("name", "stage"), list(_overrides(stages).items()))
        for table in DERIVED_ISSUE_TABLES:
            store.execute(f"DELETE FROM {table}")
        for statement in DERIVE_SQL:
            store.execute(statement)
        store.execute("UPDATE sync_state SET derive_hash = $1", [derive_hash(stages)])


def ensure_current(store: Store, stages: dict[str, str]) -> bool:
    """Rebuild the derived tables when the stage overrides or DERIVE_VERSION changed."""
    stored = store.rows("SELECT derive_hash FROM sync_state")
    if not stored or stored[0]["derive_hash"] == derive_hash(stages):
        return False
    rebuild(store, stages)
    return True
