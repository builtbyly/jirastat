# Light Design: jirastat v1, a CLI for Jira flow statistics

**Date:** 2026-12-13
**Artifact:** light-design
**Status:** Approved
**Template version:** default/0.3.27
**Plugin version:** 0.7.16
**Agent Sessions:** claude-code: e14bb382-2496-4e8e-a939-d51c32228d0a

## Why & what

`jirastat` is a personal Python CLI. It syncs the issues of any Jira Cloud project, with their full changelogs, into a local DuckDB file. Flow metrics are then computed offline from that file: cycle time, lead time, wait vs active time, flow efficiency, throughput, aging WIP, rework and time in status. It exists to find bottlenecks, improve the process and give estimates a factual basis. Jira's own reports are too inflexible for that and too slow to query repeatedly.

The repository is empty (no commits), so v1 is built from scratch. It is a core library (sync, store, derive, filter engine, metrics) that returns plain data, with a thin typer + rich CLI on top. Every command supports `--json` and `--csv`, so a later web UI can read the JSON output or the DuckDB file directly. It is installed with `uv tool install`.

This repository may later move to a company GitHub org, so nothing company-specific is committed: no site URL, field IDs, team IDs or project keys in code, README or tests. Test fixtures are synthetic. The README uses `https://example.atlassian.net`. Values specific to the user's team are discovered by `jirastat init` and written only to the user's config file.

**Out of scope for v1, documented in the README roadmap:**

- **Slice 2:** `forecast`, a Monte Carlo forecast over the weekly throughput samples, answering "how many items by date X" and "when will N items be done".
- **Later:** GitHub PR and review data as a second source, business-day durations, charts, and a web UI that reads the JSON output or the DuckDB file.

Done when:

- [ ] `uv tool install .` puts `jirastat` on the PATH. `jirastat --help` lists `init`, `sync`, `cycle`, `throughput`, `aging`, `rework`, `status-time`, `issues` and `fields`. · `verify: uv tool install --force . && jirastat --help`
- [ ] `jirastat init` validates credentials against `/myself`. It discovers fields and statuses, then writes a profile to `~/.config/jirastat/config.toml` and never writes the API token there. · `verify: uv run pytest tests/test_cli_init.py` (respx-mocked Jira; asserts the config contains no token)
- [ ] `jirastat sync` behaves as follows. The first run is a full sync. Later runs are incremental. A changed JQL or `--full` triggers a full resync. Issues that left the JQL scope are deleted, with the count reported. Changelogs come from the bulk endpoint by default and from the per-issue endpoint with `--changelog-source per-issue`. · `verify: uv run pytest tests/test_sync.py`
- [ ] Derived tables are rebuilt from the stored raw JSON without any network call, both on every sync and whenever the stage mapping in the profile changes. · `verify: uv run pytest tests/test_derive.py -k rederive`
- [ ] `cycle`, `throughput`, `aging`, `rework`, `status-time` and `issues` return hand-computed expected values on the synthetic golden dataset. `cycle` reports how many issues it left out because they never went through an active status. · `verify: uv run pytest tests/test_metrics.py`
- [ ] Filtering works in all three tiers: flags, `--where` expressions, and named filters that can be combined. An unknown field in `--where` fails and prints the field list. · `verify: uv run pytest tests/test_filters.py`
- [ ] Every command accepts `--json` and `--csv`. `--group-by` works with one level. A multi-valued grouping says that issues count in several groups. `assignee` is never a default grouping. · `verify: uv run pytest tests/test_cli_output.py`
- [ ] The repository contains no company-specific values, and lint is clean. · `verify: uv run ruff check . && uv run pytest tests/test_no_company_data.py`
- [ ] Against the user's real site, `jirastat init`, `jirastat sync` and `jirastat cycle --json` complete and produce plausible numbers. · `verify: the user runs them from their own terminal (the sandbox blocks live Jira calls)`

## How - Program design

**Project.** A uv project needing Python ≥ 3.11 (`tomllib` is in the stdlib from 3.11, and the current typer and duckdb releases require it). Runtime dependencies: `typer`, `rich`, `duckdb`, `httpx`, `keyring` and `tomli-w`. Dev dependencies: `pytest`, `respx` and `ruff`. The entry point is `jirastat = "jirastat.cli:app"`.

**Package layout** (`src/jirastat/`):

| Module | Responsibility |
|---|---|
| `config.py` | Reads and writes `~/.config/jirastat/config.toml` with `tomllib` / `tomli-w`. Resolves the profile from `--profile`, then `JIRASTAT_PROFILE`, then `default_profile`. Gives the store path `~/.local/share/jirastat/<profile>.duckdb`. Both base directories honor `XDG_CONFIG_HOME` / `XDG_DATA_HOME`, so tests can redirect them. |
| `auth.py` | Gets the API token from `JIRASTAT_API_TOKEN`, then from the keyring (service `jirastat`, username = profile email). `init` can save the token to the keyring. |
| `jira/client.py` | httpx client with basic auth (email + token). `search(jql, fields)` uses `POST /rest/api/3/search/jql` and loops on `nextPageToken`, with no token on page 1. Also `myself()`, `fields()` and `statuses()`. Retries 429 and 503: wait for `Retry-After` when present, otherwise exponential backoff from 2 s with jitter, capped at 60 s, at most 6 attempts. |
| `jira/changelog.py` | `ChangelogSource` protocol, `fetch(issue_ids) -> dict[issue_id, list[history]]`. `BulkSource` uses `POST /rest/api/3/changelog/bulkfetch` in chunks of 1000 issue IDs, looping on `nextPageToken`. `PerIssueSource` uses `GET /rest/api/3/issue/{id}/changelog` and loops on `startAt` until `isLast`. Both normalize `created` to a UTC datetime at ingest: ISO strings with a `+0000`-style offset are parsed, and an integer epoch is read as milliseconds above 1e11 and seconds otherwise. |
| `store.py` | Opens the DuckDB file, creates the schema and runs parameterized SQL. |
| `sync.py` | Orchestrates the full and incremental sync, scope reconciliation and sync state. |
| `derive.py` | Rebuilds every derived table from the raw tables, using the profile's stage mapping. |
| `filters/` | `fields.py` is the field registry. `parser.py` turns a `--where` expression into an AST. `compile.py` turns the AST into a SQL fragment plus parameters. `options.py` turns the flags and named filters into the same AST. |
| `metrics/` | `cycle.py`, `throughput.py`, `aging.py`, `rework.py`, `status_time.py`, `issues.py`. Each takes a store, a compiled filter, a window, a group-by and a clock, and returns a `Result(rows, meta)` of plain dicts. |
| `output.py` | Renders a `Result` as a rich table (the default), `--json` or `--csv`. |
| `cli.py` | Typer app. Shared options: `--profile --json --csv --type --label --exclude-label --epic --assignee --since --until --by --where --filter --group-by`. |
| `clock.py` | Injectable `now()`, so tests can freeze time. |

**Config shape.** All values below are placeholders. Real values exist only in the user's file.

```toml
default_profile = "team"
[profiles.team]
site = "https://example.atlassian.net"
email = "you@example.com"
jql = "project = ABC"
changelog_source = "bulk"                  # or "per-issue"
[profiles.team.fields]                     # discovered by init, by field name
team = "customfield_NNNNN"
[profiles.team.stages]                     # per-status overrides; default comes from the status category
"In Review" = "active"
[profiles.team.filters]
clean = "not labels has security-auto and created >= -365d"
```

**Store schema** (one DuckDB file per profile; timestamps are `TIMESTAMPTZ` in UTC):

- `sync_state`: one row holding `jql_hash`, `last_sync_started`, `jira_timezone` (from `/myself`), `derive_hash` and `changelog_source`.
- `raw_issues(issue_id PK, key, updated, json JSON, fetched_at)`: the whole issue as returned with `fields: ["*all"]`.
- `raw_changelogs(issue_id, history_id, created, json JSON, PK(issue_id, history_id))`: every history with every item, for every field.
- `statuses(status_id PK, name, category_key)`: refreshed from `GET /rest/api/3/status` on each sync.
- `issues(issue_id PK, key, type, summary, status, stage, assignee, epic, created, resolved, updated)`. `epic` is the key of the parent issue whose type is Epic. `resolved` is the derived time of the last entry into done, and is null unless the issue is in a done stage now.
- `issue_labels(issue_id, label)`.
- `transitions(issue_id, at, from_status, to_status, from_stage, to_stage, author)`: status changes only.
- `field_changes(issue_id, history_id, at, field, field_id, from_value, from_string, to_value, to_string, author)`: every changelog item.
- `status_intervals(issue_id, status, stage, started, ended)`: `ended` is null for the current status.
- `issue_metrics(issue_id PK, first_active_at, last_done_at, cycle_time, lead_time, active_time, wait_time, flow_efficiency, reopens, back_transitions)`: durations in fractional calendar days.
- `issue_view`: a DuckDB table macro taking `now`. It joins `issues`, `issue_metrics` and a `labels` list aggregated from `issue_labels`, and adds `age`, computed at query time. Every metric and filter queries this macro.

**Sync** (`sync.py`):

1. Load the profile and token. Call `/myself` for the timezone and refresh `statuses`.
2. Strip any trailing `ORDER BY` from the profile JQL. Run a full sync if `--full` is given, there is no state yet, or `sha256(jql)` differs from `jql_hash`. A full sync empties the raw and derived tables first.
3. An incremental sync searches `(<jql>) AND updated >= "<cursor>"`. The cursor is `last_sync_started` minus 5 minutes, formatted as `yyyy-MM-dd HH:mm` in the Jira user's timezone, because JQL dates have minute precision and use that timezone. Issues returned are upserted into `raw_issues`. Their changelogs are fetched through the configured `ChangelogSource`, and the issue's `raw_changelogs` rows are replaced.
4. Scope reconciliation runs on every incremental sync: a key-only search over the full JQL (`fields: ["id"]`). Stored issues missing from that result are deleted from every table, and the count is reported (`removed 3 issues no longer in scope`).
5. Raw writes and the new `sync_state` commit in one transaction, with `last_sync_started` = the UTC time step 1 began. A failed sync leaves the previous state untouched.
6. `derive.rebuild()` runs, and sync prints counts: fetched, changelogs, removed, total stored.

**Derive** (`derive.py`) always rebuilds all derived tables from raw. That is cheap at a few thousand issues, and it is what makes the store re-derivable without a resync. `derive_hash` = hash(stage overrides + `DERIVE_VERSION`). Any command that opens the store re-derives first if the hash differs, so editing `[stages]` takes effect without a sync.

- **Stage of a status:** the profile override, matched case-insensitively by name. Otherwise the status category: `new`→queue, `indeterminate`→active, `done`→done, unknown→queue.
- **Timeline:** starts at `created` in the initial status. That is the `from` of the earliest status change, or the current status if the issue has none. Each status change closes one interval and opens the next.
- **Metrics:**
  - `last_done_at` is the last entry into a done stage, and only for issues that are in a done stage now.
  - `first_active_at` is the first entry into an active stage.
  - `cycle_time` = `last_done_at − first_active_at`. It is null when there is no active entry, and those issues are counted in the `excluded` note.
  - `lead_time` = `last_done_at − created`.
  - `active_time` = time in active stages before `last_done_at`.
  - `wait_time` = `lead_time − active_time`.
  - `flow_efficiency` = `active_time / lead_time`.
  - `reopens` counts done→non-done transitions. `back_transitions` counts active→queue transitions. Both are counted for every issue.
  - `age` (open issues in an active stage) = `now − first_active_at`.

**Filters.**

- **Field registry.** Each field has a name, kind (stored/derived), type (string, multi, date, duration, number), SQL expression and description. It backs both `--where` and the `fields` command.
- **Fields:**
  - Stored: `type status labels assignee epic created resolved`.
  - Derived: `cycle_time lead_time wait_time active_time flow_efficiency age reopens back_transitions`.
- **Grammar:**
  - Comparisons are `field op value`, with `op` one of `= != < <= > >=`, plus `field in (v1, v2)` and `field has v`. `has` applies only to multi-valued fields.
  - Expressions combine with `and/or/not` and parentheses.
  - Values are bare words or quoted strings.
  - Duration literals `12h 3d 2w` become days. Dates are `YYYY-MM-DD` or relative `-30d` (relative to the injected now).
- **Errors.** An unknown field raises an error listing the registry's field names. A type mismatch, such as `has` on a single-valued field or a duration compared to a date, raises an error naming the field.
- **Flags and named filters.** Flags and `--filter name`, which can be repeated, compile to the same AST, all joined with `and`. Compilation emits a `WHERE` fragment with `$n` parameters, never interpolated values.

**Windows and grouping.**

- **Windows.** `--since/--until` (dates or relative) apply to the event each metric measures. That is `resolved` for `cycle`, `throughput`, `rework` and `status-time`. `aging` uses now and takes no window. `issues` applies a window only when `--since/--until` are given. `--by created|resolved|updated` overrides the date field. The default window for windowed metrics is the last 90 days.
- **Grouping.** `--group-by type|epic|label|assignee|week|month` gives one level. `week` uses ISO weeks and `month` uses calendar months of the window's date field. Grouping by `label` puts an issue in every group it matches, and `meta.notes` says how many issues counted in more than one group. `assignee` is never a default and is never stored in named filters.

**Commands.**

- `cycle`: count, p50/p85/p95 of cycle and lead time, mean wait and active time, median flow efficiency, and `meta.excluded_from_cycle`. Percentiles use DuckDB `quantile_cont`.
- `throughput`: resolved issues per ISO week across the window, zero weeks included. Also mean, standard deviation, min, max and coefficient of variation.
- `aging`: open issues in an active stage, sorted by `age` descending. Each is compared against the p50 and p85 of cycle time, taken from issues resolved in the last 90 days that match the same filters, and marked `> p85` or `> p50`.
- `rework`: the share of issues with at least one reopen or back-transition, totals, and the issues ranked by `reopens + back_transitions`.
- `status-time`: per status (with its stage) over the selected issues. Shows how many issues visited it, the median and p85 days per visit-issue, and its share of total time. Intervals are clipped at `resolved` or now.
- `issues`: the issues behind any number, as key, summary, type, status, stage, created, resolved and every derived field, with the same filters.
- `fields`: the registry table.
- `init`: prompts for site, email, token (hidden input, optionally saved to the keyring) and JQL. It calls `/myself`, `/field` (recording the IDs of fields named `Team` and `Epic Link` when they exist) and `/status` (printing each status with its default stage). Then it writes the profile and makes it the default when it is the first one.
- `sync [--full] [--changelog-source bulk|per-issue]`: the flag overrides the profile's `changelog_source`. When bulk fetch fails with a 4xx other than 429, the error message suggests `--changelog-source per-issue`.

**Output contract.**

- `--json` prints `{"meta": {...}, "data": [...]}`. `meta` holds the profile, the resolved filter expression, the window, `--by`, the group-by, the counts and the notes.
- `--csv` prints `data` rows only, with the notes on stderr.
- The default view is a rich table with the notes printed under it.

**Tests** (`tests/`):

- `fixtures.py` has builders such as `make_issue(key, created, type, labels, transitions=[(at, from_status, to_status)])`. They produce Jira-shaped search, bulkfetch and per-issue changelog payloads, plus a status list with categories.
- HTTP is mocked with respx.
- Metrics run against a small hand-computed golden dataset under a frozen clock. The dataset covers a queue→done issue, a reopen, a back-transition, a stage override, a multi-label issue and an open aged issue.
- The CLI is tested through typer's `CliRunner` with `XDG_*` directories pointed at `tmp_path`.
- No test touches a live Jira.

## Plan

1. Scaffold the uv project (`pyproject.toml`, `src/jirastat/__init__.py`, `cli.py` with empty command stubs, `tests/test_smoke.py`, ruff config, `.gitignore`). · `verify: uv run pytest -q passes and uv run jirastat --help lists all nine commands`
2. Tests first for `config.py`, `clock.py` and `auth.py`: profile resolution order, XDG paths, TOML round-trip, token from env then keyring (keyring patched). Then implement. · `verify: uv run pytest tests/test_config.py tests/test_auth.py`
3. Tests first (respx) for `jira/client.py`: `nextPageToken` paging, 429 with and without `Retry-After`, a 503 retry, giving up after 6 attempts. Then implement. · `verify: uv run pytest tests/test_client.py`
4. Tests first for `jira/changelog.py`: bulk chunking at 1000 IDs and token paging, per-issue `startAt`/`isLast` paging, normalizing ISO, epoch-second and epoch-millisecond `created` values. Add `tests/fixtures.py` builders. Then implement. · `verify: uv run pytest tests/test_changelog.py`
5. Tests first for `store.py` and `sync.py`:
   - first run is full;
   - incremental JQL carries the 5-minute overlap in the Jira timezone;
   - a JQL change triggers a full resync;
   - changelog replacement;
   - scope reconciliation deletes and reports the count;
   - state is unchanged after a failure.

   Then implement. · `verify: uv run pytest tests/test_sync.py`
6. Golden tests first for `derive.py`: stages from categories and overrides, transitions, field_changes, status_intervals, every `issue_metrics` column, and re-derive when `[stages]` changes, with no HTTP mock registered. Then implement, including the `issue_view` macro. · `verify: uv run pytest tests/test_derive.py`
7. Tests first for `filters/`: parsing every operator, `and/or/not`, parentheses, duration, date and relative literals, `has` on `labels`, the unknown-field error listing the fields, type errors, flags plus repeated `--filter` joined with `and`, parameterized SQL. Then implement. · `verify: uv run pytest tests/test_filters.py`
8. Tests first for `output.py` and the shared CLI options: table, `--json` meta/data shape, `--csv` with notes on stderr, profile selection. Then implement. · `verify: uv run pytest tests/test_cli_output.py`
9. Tests first (CliRunner + respx) for the `init`, `sync` and `fields` commands, asserting the written config has no token. Then implement. · `verify: uv run pytest tests/test_cli_init.py tests/test_cli_sync.py`
10. Golden tests first for the `cycle` and `issues` metrics and commands: percentiles, the excluded-from-cycle count, the default 90-day window, `--by`, `--group-by type`, and the label-grouping note. Then implement. · `verify: uv run pytest tests/test_metrics.py -k "cycle or issues"`
11. Golden tests first for `throughput` (zero weeks, variation stats) and `aging` (ranking against the p50/p85 of the last 90 days). Then implement. · `verify: uv run pytest tests/test_metrics.py -k "throughput or aging"`
12. Golden tests first for `rework` and `status-time` (clipping at resolved or now). Then implement. · `verify: uv run pytest tests/test_metrics.py -k "rework or status_time"`
13. Write `README.md`: install via `uv tool install`, `init` with the `https://example.atlassian.net` placeholder, token via env or keyring, an example for each command and filter tier, and a roadmap with slice 2 `forecast` (Monte Carlo on weekly throughput) and the later items. Add `tests/test_no_company_data.py`, which scans tracked files for `atlassian.net` hosts other than `example.atlassian.net` and for `customfield_` followed by digits. · `verify: uv run ruff check . && uv run pytest -q`
14. The user runs the tool against the real site from their own terminal. · `verify: uv tool install --force . && jirastat init && jirastat sync && jirastat cycle --json succeed with plausible numbers`

## Decisions

| ID | Title | Context | Options | Choice | Rationale | Source | Consequences |
|----|-------|---------|---------|--------|-----------|--------|--------------|
| LD-D-1 | One design for all of v1 | Nine commands plus sync are a lot for one light-implement run | All of v1 in one design with early-value task order; first slice only; v1 in two groups with a checkpoint | All of v1 in one design. Tasks are ordered so sync → derive → cycle/issues work early, and slice 2 and later items are documented in the README roadmap | The other four commands are thin once store, derive and filters exist. A second design would mostly repeat this one | user | `forecast` and the later items stay out of v1 code and appear in the roadmap |
| LD-D-2 | Changelog source | A full sync of thousands of issues takes thousands of per-issue calls. The bulk endpoint takes 1000 issues per call, but its response shape is partly unverified (epoch `created`) | Per-issue only; bulk default with per-issue switch; bulk only | Bulk default behind a `ChangelogSource` interface, with `--changelog-source per-issue` / profile `changelog_source` as the fallback and timestamps normalized at ingest | Recon: `bulkfetch` takes up to 1000 issues per call, and its doc example shows an epoch `created` while the per-issue endpoint shows ISO | user | No automatic fallback. A failed bulk call suggests the switch |
| LD-D-3 | Issues leaving the JQL scope | Incremental `updated >=` never returns issues that no longer match, so they would stay and skew the metrics | Ignore until `--full`; delete on a key-only reconciliation; keep with an out-of-scope flag | Key-only search over the full JQL on every incremental sync, deleting the missing issues from all tables and reporting the count | The store mirrors the JQL, which defines what is measured. A flag would burden every query | user | One extra cheap search per sync |
| LD-D-4 | Package layout | The core library and the CLI must stay separable for a future UI | Flat modules; `src/jirastat/` with `jira/`, `filters/` and `metrics/` subpackages | `src/jirastat/` src layout as in the module table | Keeps the CLI thin. Metrics return plain `Result(rows, meta)` that the CLI and a future UI share | auto (decided design: core library + thin CLI) | `cli.py` and `output.py` are the only modules that know about typer or rich |
| LD-D-5 | Python floor and dependencies | The tool needs a supported baseline | 3.10 + tomli; 3.11 + stdlib tomllib | Python ≥ 3.11 with typer, rich, duckdb, httpx, keyring, tomli-w; dev deps pytest, respx, ruff | Recon: current typer 0.29 and duckdb 2.0 require ≥ 3.11, and `tomllib` is in the stdlib from 3.11 | auto (recon: PyPI metadata) | The local Python 3.11.6 is enough |
| LD-D-6 | Search endpoint | The legacy `/rest/api/3/search` is being removed | Legacy GET search; `GET /search/jql`; `POST /search/jql` | `POST /rest/api/3/search/jql` with `nextPageToken`, sending no token on page 1 | Recon: the legacy endpoint "should not be used for new integrations". JRACLOUD-94632 reports a first-page token bug on GET | auto (recon: Atlassian REST v3 docs) | There is no `total`, so progress shows counts as they arrive |
| LD-D-7 | Incremental cursor | JQL dates have minute precision and use the Jira user's timezone | Exact cursor in UTC; cursor minus overlap in the user's timezone | `last_sync_started − 5 min`, formatted `yyyy-MM-dd HH:mm` in the timezone from `/myself`. Upserts deduplicate the overlap | Recon: JQL accepts minutes only, without a timezone suffix, and reads dates in the profile timezone | auto (recon: JQL date format) | A few issues are refetched on each sync |
| LD-D-8 | Derive strategy | Derived tables must be re-derivable without a resync | Incremental derive; full rebuild from raw | A full rebuild on every sync, and on open when `derive_hash` (stage overrides + `DERIVE_VERSION`) changes | A few thousand issues rebuild in well under a second in DuckDB, and one code path is simpler to test | auto (decided design: re-derivable without resync) | Editing `[stages]` takes effect on the next command |
| LD-D-9 | Wait time definition | Done time between a reopen and the last done has no stage of its own in the wait/active split | Count it as wait; exclude it from lead time | `wait_time = lead_time − active_time`, so time in done before a reopen counts as wait | Keeps `wait + active = lead` exact, which makes flow efficiency `active / lead` unambiguous | auto (decided design: lead split into wait vs active) | Reopened issues show lower flow efficiency, which is the signal wanted |
| LD-D-10 | Meaning of `resolved` | Jira's `resolutiondate` is unreliable when stage overrides map a status without a resolution to done | Jira `resolutiondate`; derived last entry into done | Derived `last_done_at`, set only when the issue is in a done stage now | Consistent with the cycle and lead time definitions. Works for the loose 3-status workflow | auto (decided design: cycle ends at last entry into done) | The `--by resolved` window and the `resolved` filter field use the derived value |
| LD-D-11 | Percentile method | p50/p85/p95 depend on the interpolation method at about 145 samples | Nearest-rank; linear interpolation | DuckDB `quantile_cont` (linear) | Built in, and stable at small sample sizes | auto (DuckDB built-ins) | Values can fall between observed durations |
| LD-D-12 | Default window | Windowed metrics need a default when `--since` is absent | All history; last 30 days; last 90 days | Last 90 days | Matches the first project's cadence of about 145 resolved issues per 90 days, which is enough samples for p85 | auto (session prompt: data traits) | The `aging` reference p85 uses the same 90 days |
| LD-D-13 | Output contract | JSON must serve a future UI. CSV must stay rectangular | Bare rows; meta + data envelope | JSON `{meta, data}`. CSV prints data rows only, with notes on stderr | Notes such as the excluded count and the multi-group note must survive in JSON without breaking CSV | auto (decided design: every command `--json`/`--csv`) | The UI reads `meta` for the context of each number |
| LD-D-14 | Test strategy | No live Jira in tests, and no company data in fixtures | Recorded real responses; synthetic builders + respx + golden datasets | Synthetic fixture builders, respx HTTP mocks, golden hand-computed metric datasets under a frozen clock, and CliRunner tests. Live verification is a manual step for the user | The decided design forbids real data. The sandbox blocks live calls | auto (session prompt: synthetic fixtures only) | The unverified bulk response shape is confirmed only by the user's first real sync |
| LD-D-15 | `ORDER BY` in the profile JQL | Wrapping the JQL as `(<jql>) AND updated >= …` breaks when it ends in `ORDER BY` | Reject it; strip it | Strip a trailing `ORDER BY` clause before composing | Order is irrelevant to sync, and stripping is friendlier than an error | auto (sync composition) | Change detection hashes the stripped JQL |
| LD-D-16 | Age definition | `aging` ranks open active items against the cycle time p85 | Since created; since first active entry | `now − first_active_at` for open issues in an active stage | Compares like with like: cycle time also starts at the first active entry | auto (decided design: cycle time start) | Queue-only open issues have no age |
| LD-D-17 | Retry policy | Jira returns 429 (burst) and some 503s, sometimes without `Retry-After` | No retry; fixed sleep; `Retry-After` + exponential backoff | `Retry-After` when present, otherwise 2 s doubling with jitter, a 60 s cap and 6 attempts | Recon: `Retry-After` is the preferred signal and is sometimes missing. The guidance suggests exponential backoff with jitter | auto (recon: Atlassian rate-limiting docs) | A long outage fails the sync without advancing its state |
| LD-D-18 | Token lookup | The token must never be in the config file | Env only; keyring only; env then keyring | `JIRASTAT_API_TOKEN`, then keyring service `jirastat` keyed by the profile email | The decided design names both sources. Env first makes CI-style and one-off use easy | auto (decided design: env var or macOS keychain) | `init` offers to save the token to the keyring |

## Implementation deviations

> *Guidance:* Left empty by light-design; light-implement adds one row per deviation, or "None."

| #   | Task | Type (change/gap) | Description | Date |
| --- | ---- | ----------------- | ----------- | ---- |
| 1 | 8 | change | Testing the output contract and shared options needs a command that reads a store, so the `issues` metric landed in task 8. Task 10 added its golden tests. | 2026-12-13 |
| 2 | 7, 10 | gap | Windows are `since <= date < until`. `--until` defaults to now; a windowed metric given only `--until` covers the 90 days before it. | 2026-12-13 |
| 3 | 10 | gap | `issues` applies a window on `resolved` unless `--by` says otherwise, so `issues --since X` lists the issues behind `cycle --since X`. | 2026-12-13 |
| 4 | 10 | gap | `cycle` computes its count and every statistic over the issues with a cycle time. A group whose issues were all excluded has no row; `meta.excluded_from_cycle` still counts them. | 2026-12-13 |
| 5 | 7 | gap | Matches on `type`, `status`, `assignee` and `epic` ignore case; `labels has` is exact. `!=` uses `IS DISTINCT FROM`, so it keeps issues with an empty value, and `not` treats an unknown comparison as false. | 2026-12-13 |
| 6 | 7 | gap | A named filter that mentions `assignee` fails with an error that points to `--assignee`, which is how `assignee is never stored in named filters` is enforced. | 2026-12-13 |
| 7 | 11 | gap | `throughput --group-by week` or `month` picks the bucket (ISO week by default, calendar month on request); any other grouping gives one zero-filled series per group. | 2026-12-13 |
| 8 | 11 | change | The throughput statistics (sample standard deviation; `cv` empty when the mean is 0), the rework totals and the aging reference go in `meta.summary` or `meta.reference`. The table view prints `meta.summary` as a second table; CSV omits it. | 2026-12-13 |
| 9 | 11 | gap | `aging` compares against one reference (p50/p85 over the filtered set), whatever the grouping. Its week/month grouping uses `created` unless `--by` is given. `--since/--until` are ignored with a note. | 2026-12-13 |
| 10 | 12 | gap | `status-time` drops intervals that start at or after the clip point, so the done status a resolved issue sits in does not count as a zero-day visit. | 2026-12-13 |
| 11 | 12 | gap | `rework` ranks only issues with at least one reopen or back-transition; the share and totals cover every selected issue. | 2026-12-13 |
| 12 | 8, 10 | gap | `week` and `month` buckets use UTC, like every stored timestamp. | 2026-12-13 |
| 13 | 9 | change | `init` also takes `--site`, `--email`, `--jql` and `--save-token/--no-save-token`, reads the token from `JIRASTAT_API_TOKEN` when set, and prompts on stderr. Re-running it keeps the profile's stages, filters and `changelog_source`. `init`, `sync` and `fields` print through the output contract, so they accept `--json` and `--csv`. | 2026-12-13 |
| 14 | 5 | gap | A full resync reports `removed` as the previously stored issues that the new fetch did not return. | 2026-12-13 |
| 15 | 8, 9 | change | `--csv` is gone. Every command with output takes `--format table\|json\|csv` (default `table`) and `--json`, short for `--format json`. `--json --format csv` fails. Output never switches to JSON on its own when piped. | 2026-12-13 |
| 16 | 10 | change | `cycle` prints one row per metric, `cycle`, `lead`, `wait` and `active` (unit `days`) and `flow_efficiency` (unit `%`, so its statistics are percentages), with `n`, `mean`, `p50`, `p85`, `p95` and `unit` after the group column. This replaces the single row of named percentiles, means and the median flow efficiency. | 2026-12-13 |
| 17 | 9 | change | `sync` prints one summary line in the table format and a transient progress bar on stderr while it fetches. `--format json\|csv` still print the counts. | 2026-12-13 |
| 18 | - | addition | Slice 2 `forecast` built at the user's request: Monte Carlo over the whole ISO weeks of the history window, 10,000 trials with a fixed seed, `--items` (default: open issues matching the filters), `--start` and `--deadline`. Scope growth stays on the roadmap. | 2026-12-14 |
| 19 | - | change | Windows never reach before the synced data: a `--since` before the first issue's creation warns, and the forecast's history leaves out weeks before the data and after today. An `--until` date counts through that day (`meta.window.through`). The default window stays 90 days, unlike ghstat's, because a sync fetches the project's whole history. A forecast verdict is bold, never colored. | 2026-12-14 |
| 20 | - | change | `throughput` counts only the whole ISO weeks (or calendar months) inside the window and notes when it left out a partial one at either end. The title shows the span counted. | 2026-12-14 |
| 21 | - | change | Forecast, matched to ghstat: a `history:` note with the weeks, slowest and busiest week and mean; an `--until` after today is an error that suggests `--deadline`; the finish date is the last day of the last week, and a deadline counts its own day; `forecast --help` draws the history and the future around today. | 2026-12-14 |
| 22 | - | change | `init` writes a commented config (what each key does, examples for stages and filters) and edits the file in place with tomlkit, so jirastat's comments and the user's survive. Status names that Jira sends HTML-escaped read plain (`DERIVE_VERSION` 2). | 2026-12-14 |
| 23 | - | change | A title wider than the terminal breaks before its parenthesis. A `--since` before the synced data starts the window, and its title, on the day the data starts; the warning stays. | 2026-12-14 |
| 24 | - | gap | `--where` takes `field is empty` and `field is not empty`, for any field. The plan had no way to ask for a missing value: `resolved = null` fails as a bad date. | 2026-12-14 |
| 25 | - | addition | `growth`, from the roadmap's scope growth: per epic, the issues it held when work on it started, the joins and leaves since, the issues it holds now and the growth in percent and per week. A new derived table, `epic_memberships`, holds one row per stay of an issue in an epic, from the `IssueParentAssociation` changes (`DERIVE_VERSION` 3). `--since` replaces each epic's work start, and `--epic` picks epics by membership instead of filtering on the current epic. The forecast does not use it yet. | 2026-12-14 |
| 26 | - | addition | `forecast --growth`, from the roadmap. Each history week holds the issues resolved and the net that joined the work, and a simulated week replays both from the same past week; a future ends when nothing is left of the items and what joined. Without `--epic`, what joined is the issues created that match the filters. With `--epic`, it is the epics' joins minus leaves from `epic_memberships`, among the issues the other filters pick, while the items and the resolved counts keep the current-epic filter. Both counts use throughput's week buckets (`throughput.per_bucket`). The output adds a `growth:` note, `joined/week` in the inputs and `meta.growth` and `meta.joined` in JSON, and the headline counts `+ growth`. Without `--growth` the numbers do not change; the scope note now reads `assumes no new work joins; --growth replays how it grew`. | 2026-12-14 |
| 27 | - | change | Matched to ghstat. Global options before the command, honored by every command: `--config FILE` (`JIRASTAT_CONFIG`) names the config file and `--db FILE` (`JIRASTAT_DB`) the store, which otherwise is the profile's own. `JIRASTAT_PROFILE` is `--profile`'s env var. A `config` command prints the resolved files, profile, settings and last sync, and says whether the API token is set and where it comes from, never the token. `cycle` is now `cycle-time`; `cycle` stays as a hidden alias. Help wording, option order, `[default: …]` and `; default: …` phrasing, example layout and option-value errors (`--flag 'value': choose one of …`) follow ghstat. | 2026-12-15 |
| 28 | - | change | `forecast --growth` under a filter that names `status` reads each issue's status as it was at the time, from `status_intervals`: an issue joins when its status starts to match and leaves when it stops, in place of joining when created. With `--epic`, an issue is in the work while it is in an epic and its status matches. The interval an issue is in now takes its current status, so growth agrees with the items and the resolved counts. Other fields keep their current value. A note, `new work: an issue joins when its status starts to match`, says so. Without `status` in the filter nothing changes; `Compiled.fields` holds the fields the parsed filter names. | 2026-12-15 |
