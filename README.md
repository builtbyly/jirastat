# jirastat

`jirastat` syncs the issues of a Jira Cloud project, with their full changelogs, into a local DuckDB file. It then computes flow metrics from that file without touching the network: cycle time, lead time, wait and active time, flow efficiency, throughput, aging work in progress, rework and time in status. Use it to find bottlenecks and to give estimates a factual basis.

Every command prints a table by default, and `--json` or `--csv` on request. A script or a web UI can read the JSON output or query the DuckDB file directly.

## Requirements

- Python 3.11 or newer.
- [uv](https://docs.astral.sh/uv/).
- A Jira Cloud account and an API token, created at <https://id.atlassian.com/manage-profile/security/api-tokens>.

## Install

From a clone of this repository:

```sh
uv tool install .
jirastat --help
```

The help lists `init`, `sync`, `cycle`, `throughput`, `aging`, `rework`, `status-time`, `issues` and `fields`. To upgrade after pulling changes, run `uv tool install --force .`.

## Set Up a Profile

A profile names one Jira site and the JQL that defines what is measured. Run `init` and answer the prompts:

```sh
jirastat init --profile team
```

`init` asks for the site (for example `https://example.atlassian.net`), your email, the API token (hidden input), whether to save the token to the keyring, and the JQL (for example `project = ABC`). It then:

1. validates the credentials against `/rest/api/3/myself`;
2. records the IDs of the fields named `Team` and `Epic Link`, when the site has them;
3. prints every status with the stage it maps to by default;
4. writes the profile to `~/.config/jirastat/config.toml` and makes it the default profile if it is the first one.

The token is never written to the config file. `jirastat` reads it from `JIRASTAT_API_TOKEN` first, then from the keyring (service `jirastat`, username = the profile email). For scripted setup, pass `--site`, `--email`, `--jql` and `--save-token` or `--no-save-token`, and export `JIRASTAT_API_TOKEN`.

The config file looks like this:

```toml
default_profile = "team"

[profiles.team]
site = "https://example.atlassian.net"
email = "you@example.com"
jql = "project = ABC"
changelog_source = "bulk"

[profiles.team.fields]
team = "customfield_NNNNN"

[profiles.team.stages]
"In Review" = "active"
"Blocked" = "queue"

[profiles.team.filters]
clean = "not labels has security-auto and created >= -365d"
```

Commands pick the profile from `--profile`, then `JIRASTAT_PROFILE`, then `default_profile`. Each profile has its own store at `~/.local/share/jirastat/<profile>.duckdb`. Both locations honor `XDG_CONFIG_HOME` and `XDG_DATA_HOME`.

### Stages

Every status maps to one of three stages: `queue` (waiting), `active` (being worked on) or `done`. By default the stage comes from the Jira status category: `To Do` categories map to `queue`, `In Progress` categories to `active`, and `Done` categories to `done`. A status in an unknown category maps to `queue`.

Override a status in `[profiles.<name>.stages]`, matched by name and ignoring case. A `Blocked` status in the `In Progress` category, for example, usually belongs in `queue`. The metrics are rebuilt from the stored raw data the next time any command opens the store, so an override takes effect without a sync.

## Sync

```sh
jirastat sync
```

The first sync fetches every issue that matches the JQL, with all fields, plus every changelog entry. Later syncs are incremental: they fetch issues updated since the previous sync started, minus a five-minute overlap. A changed JQL or `--full` empties the store and fetches everything again.

Each incremental sync also runs a cheap search for the IDs that match the JQL now. Stored issues that no longer match are deleted, and the output reports how many (`removed 3 issues no longer in scope`).

Changelogs come from the bulk endpoint (`/rest/api/3/changelog/bulkfetch`, 1000 issues per call). If that endpoint fails on your site, use the per-issue endpoint, which makes one call per issue:

```sh
jirastat sync --changelog-source per-issue
```

To make the per-issue endpoint the default, set `changelog_source = "per-issue"` in the profile.

The sync commits all raw writes and its new state in one transaction, so a failed sync leaves the previous state in place. Rate limits (HTTP 429) and HTTP 503 are retried up to six attempts, honoring `Retry-After`.

## Metrics

Durations are calendar days. Each issue's timeline starts at its creation, in its initial status, and every status change ends one interval and starts the next.

| Metric | Definition |
|---|---|
| `resolved` | Last entry into a done stage; empty unless the issue is in a done stage now |
| `cycle_time` | `resolved` minus the first entry into an active stage |
| `lead_time` | `resolved` minus `created` |
| `active_time` | Time in active stages before `resolved` |
| `wait_time` | `lead_time` minus `active_time` |
| `flow_efficiency` | `active_time / lead_time` |
| `reopens` | Transitions from done to a stage that is not done |
| `back_transitions` | Transitions from active to queue |
| `age` | For open issues in an active stage: now minus the first entry into an active stage |

`wait_time + active_time = lead_time` holds for every resolved issue. Time spent in done before a reopen counts as wait. An issue that never entered an active stage has no cycle time; `cycle` reports how many such issues it left out.

## Commands

Every metric command takes the same filter, window and grouping options. Run `jirastat <command> --help` for the full list.

### cycle

Count, p50/p85/p95 of cycle and lead time, mean wait and active time, and median flow efficiency. Percentiles use linear interpolation (DuckDB `quantile_cont`).

```sh
jirastat cycle
jirastat cycle --type Story --group-by month
```

### throughput

Resolved issues per ISO week across the window, empty weeks included, with the mean, standard deviation, minimum, maximum and coefficient of variation of the weekly counts. `--group-by month` counts per calendar month instead; any other grouping gives one series per group.

```sh
jirastat throughput --since -180d
```

### aging

Open issues in an active stage, oldest first. Each is marked `> p85` or `> p50` against the cycle time of issues resolved in the last 90 days that match the same filters.

```sh
jirastat aging --label backend
```

### rework

The share of issues with at least one reopen or back-transition, the totals, and the reworked issues ranked by `reopens + back_transitions`.

```sh
jirastat rework --group-by type
```

### status-time

For each status: how many issues visited it, the median and p85 days per issue, and its share of the total time. Intervals end at `resolved`, or now for open issues.

```sh
jirastat status-time --filter clean
```

### issues

The issues behind any number, with every derived field. Pass the same options as the metric to see its issues.

```sh
jirastat issues --where "cycle_time > 2w" --csv > slow.csv
```

### fields

The fields that `--where` accepts, with their types.

## Filters

Filters come in three tiers, and all of them combine with `and`.

**Flags.** `--type`, `--epic` and `--assignee` match any of their repeated values. `--label` requires a label, and `--exclude-label` leaves one out; both repeat.

```sh
jirastat cycle --type Bug --type Story --exclude-label spike
```

**Expressions.** `--where` takes an expression over the fields that `jirastat fields` lists:

```sh
jirastat issues --where 'labels has backend and (cycle_time > 10d or reopens > 0)'
jirastat issues --where 'status in ("In Progress", "In Review") and age > 1w'
jirastat cycle --where 'created >= 2025-01-01 and not epic = ABC-100'
```

Comparisons are `field op value` with `=`, `!=`, `<`, `<=`, `>` or `>=`, plus `field in (a, b)` and `field has value` for the multi-valued `labels`. Combine them with `and`, `or`, `not` and parentheses. Quote values that contain spaces. Matches on `type`, `status`, `assignee` and `epic` ignore case; label matches are exact. Durations are written `12h`, `3d` or `2w`; dates are `YYYY-MM-DD` or relative to now, such as `-30d`. An unknown field fails with the list of known fields.

**Named filters.** Store an expression under `[profiles.<name>.filters]` and apply it with `--filter`, which repeats:

```sh
jirastat throughput --filter clean --filter no-spikes
```

Named filters may not mention `assignee`; pass `--assignee` on the command line instead.

## Windows and Grouping

`--since` and `--until` take a date or a relative date and bound the window as `since <= date < until`. The window applies to `resolved` for `cycle`, `throughput`, `rework` and `status-time`, and defaults to the last 90 days. `issues` applies a window only when you pass `--since` or `--until`. `aging` takes no window. `--by created|resolved|updated` moves the window to another date field.

`--group-by` takes one of `type`, `epic`, `label`, `assignee`, `week` or `month`. `week` uses ISO weeks and `month` calendar months of the window's date field, in UTC. An issue with several labels counts in each of its label groups, and the output notes how many issues did. Results are never grouped by assignee unless you ask.

## Output

| Option | Output |
|---|---|
| (none) | A table, with notes printed below it |
| `--json` | `{"meta": {...}, "data": [...]}` |
| `--csv` | The data rows only; notes go to stderr |

`meta` holds the profile, the filter expression as applied, the window, `--by`, the grouping, counts and notes. Commands with a secondary table, such as the throughput statistics, put it in `meta.summary`.

## Querying the Store Directly

The store is a plain DuckDB file. Raw issues and changelogs live in `raw_issues` and `raw_changelogs`; derived data in `issues`, `issue_labels`, `transitions`, `field_changes`, `status_intervals` and `issue_metrics`. The `issue_view(now)` table macro joins them and adds `labels` and `age`:

```sh
duckdb ~/.local/share/jirastat/team.duckdb \
  "SELECT key, cycle_time FROM issue_view(now()) ORDER BY cycle_time DESC LIMIT 10"
```

## Development

```sh
uv sync
uv run pytest
uv run ruff check .
```

The tests use synthetic Jira payloads and mock HTTP with respx; none of them calls a real Jira site. `tests/test_no_company_data.py` fails if a tracked file contains an `atlassian.net` host other than `example.atlassian.net` or a numbered custom field ID.

## Roadmap

- **Slice 2: `forecast`.** A Monte Carlo forecast over the weekly throughput samples that answers "how many items by date X" and "when will N items be done".
- **Later.** GitHub pull request and review data as a second source, business-day durations, charts, and a web UI that reads the JSON output or the DuckDB file.
