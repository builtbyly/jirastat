# jirastat

`jirastat` syncs the issues of a Jira Cloud project, with their full changelogs, into a local DuckDB file. It then computes flow metrics from that file without touching the network: cycle time, lead time, wait and active time, flow efficiency, throughput, aging work in progress, rework, time in status and how much each epic grew. Use it to find bottlenecks and to give estimates a factual basis.

Every command prints a table by default, and JSON or CSV with `--format json` or `--format csv`. A script or a web UI can read the JSON output or query the DuckDB file directly.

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

The help lists `init`, `sync`, `cycle-time`, `throughput`, `aging`, `rework`, `status-time`, `issues`, `forecast`, `growth`, `fields`, `config` and `help`. `jirastat help stages`, `metrics` and `forecast` explain the terms. To upgrade after pulling changes, run `uv tool install --force .`.

## Set Up a Profile

A profile names one Jira site and the JQL that defines what is measured. Run `init` and answer the prompts:

```sh
jirastat init --profile team
```

`init` asks for the site (for example `https://example.atlassian.net`), your email, the API token (hidden input), whether to save the token to the keyring, and the JQL (for example `project = ABC`). It then:

1. validates the credentials against `/rest/api/3/myself`;
2. records the IDs of the fields named `Team` and `Epic Link`, when the site has them;
3. prints every status with the stage it maps to by default;
4. writes the profile to `~/.config/jirastat/config.toml`, or the file `--config` names, and makes it the default profile if it is the first one;
5. says where `sync` will store the issues.

The token is never written to the config file. `jirastat` reads it from `JIRASTAT_API_TOKEN` first, then from the keyring (service `jirastat`, username = the profile email). For scripted setup, pass `--site`, `--email`, `--jql` and `--save-token` or `--no-save-token`, and export `JIRASTAT_API_TOKEN`.

`init` writes a config that explains itself, and edits it in place afterward, so its comments and yours survive a later `init`. With a few overrides and a named filter added by hand, it looks like this:

```toml
# jirastat configuration. Edit freely: jirastat keeps your comments.
# Explain the terms: jirastat help stages · metrics · forecast

default_profile = "team" # used without --profile or JIRASTAT_PROFILE

# One profile per Jira scope: pick one with --profile NAME.

[profiles.team]
site = "https://example.atlassian.net"
email = "you@example.com" # the token lives in the keychain or JIRASTAT_API_TOKEN
jql = "project = ABC" # what sync fetches; a changed JQL fetches everything again
changelog_source = "bulk" # bulk, or per-issue when bulk is refused

[profiles.team.fields] # custom field IDs that jirastat init found
team = "customfield_NNNNN"

[profiles.team.stages] # queue, active or done; default: the Jira status category
"In Review" = "queue"
Blocked = "queue" # waits on another team
# see: jirastat help stages

[profiles.team.filters] # named filters: use with --filter NAME
clean = "not labels has security-auto and created >= -365d"
# see: jirastat fields, for what to filter on
```

Commands pick the profile from `--profile`, then `JIRASTAT_PROFILE`, then `default_profile`. Each profile has its own store at `~/.local/share/jirastat/<profile>.duckdb`. Both locations honor `XDG_CONFIG_HOME` and `XDG_DATA_HOME`.

Two options before the command point every command, `init` and `sync` included, at other files. `--config FILE`, or `JIRASTAT_CONFIG`, names the config file. `--db FILE`, or `JIRASTAT_DB`, names the store, whatever the profile:

```sh
jirastat --config ./team.toml --db ./team.duckdb sync
```

`jirastat config` shows what a command will use: the config file, the store, the profile and where it came from, the site, email, JQL, fields, stages and filters, and when the store last synced. For the API token it says only whether one is set and where it comes from, `JIRASTAT_API_TOKEN` or the keyring; it never prints the token.

### Stages

Every status maps to one of three stages: `queue` (waiting), `active` (being worked on) or `done`. By default the stage comes from the Jira status category: `To Do` categories map to `queue`, `In Progress` categories to `active`, and `Done` categories to `done`. A status in an unknown category maps to `queue`.

Override a status in `[profiles.<name>.stages]`, matched by name and ignoring case. A `Blocked` status in the `In Progress` category, for example, usually belongs in `queue`. The metrics are rebuilt from the stored raw data the next time any command opens the store, so an override takes effect without a sync.

## Sync

```sh
jirastat sync
```

The first sync fetches every issue that matches the JQL, with all fields, plus every changelog entry. Later syncs are incremental: they fetch issues updated since the previous sync started, minus a five-minute overlap. A changed JQL or `--full` empties the store and fetches everything again.

Each incremental sync also runs a cheap search for the IDs that match the JQL now. Stored issues that no longer match are deleted.

While it fetches, `sync` draws a progress bar on stderr: the phase (`issues`, `changelogs`, `in scope`), the items done, the average rate after 2 seconds, the elapsed time, and the time left once there is an estimate. The bar disappears when the phase ends and is not drawn when stderr is not a terminal. When the sync finishes, it prints one line:

```text
full sync: 196 issues, 2714 changelog entries (12s)
incremental sync: 3 updated, 196 stored, 1 removed (2s)
up to date, 196 stored (1s)
```

Durations of a minute or more read `1m 12s`. `sync --json` prints the counts instead: one data row with `mode`, `fetched`, `changelogs`, `removed` and `total`.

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

`wait_time + active_time = lead_time` holds for every resolved issue. Time spent in done before a reopen counts as wait. An issue that never entered an active stage has no cycle time; `cycle-time` reports how many such issues it left out.

Per epic, `growth` counts the issues that were in it at one moment and the moves in and out after it. An issue is in an epic from its creation under it, or from the change that moved it there, until the change that moved it out. Work on an epic starts when one of its issues is first in an active stage while in it.

| Metric | Definition |
|---|---|
| `at_start` | Issues in the epic when work on it started, or at `--since` |
| `added` | Issues that joined it since, moves from another epic included |
| `removed` | Issues that left it since, moves to another epic included |
| `now` | Issues in it at the end: now, or the end of the `--until` day |
| `done` | Of those, the issues resolved by then |
| `growth` | `(added − removed) / at_start` |
| `net_per_week` | `added − removed` per week since the start |

`at_start + added − removed = now` holds for every epic. An issue that leaves and comes back counts in both `removed` and `added`.

## Commands

Every metric command takes the same filter, window and grouping options. Run `jirastat <command> help` or `jirastat <command> --help` for the full list. `--config` and `--db` go before any command; see [Set Up a Profile](#set-up-a-profile).

### cycle-time

`cycle`, the command's name before it matched ghstat's, still works and is left out of the help. One row per metric: `cycle`, `lead`, `wait` and `active` time in days, and `flow_efficiency` in percent. Each row gives `n`, `mean`, `p50`, `p85`, `p95` and `unit`, after a group column when you pass `--group-by`. Every row covers the resolved issues that entered an active stage. Percentiles use linear interpolation (DuckDB `quantile_cont`).

```sh
jirastat cycle-time
jirastat cycle-time --type Story --group-by month
```

```text
Cycle time (calendar days, resolved 2025-01-01 → 2025-04-01)

 metric            n   mean    p50    p85    p95   unit
 ──────────────────────────────────────────────────────
 cycle             4    8.0    8.5    9.6    9.8   days
 lead              4   10.5   10.5   11.6   11.8   days
 wait              4    4.8    4.5    6.1    6.7   days
 active            4    5.8    5.5    7.1    7.7   days
 flow_efficiency   4   54.9   58.3   66.7   66.7   %

1 resolved issue left out: never entered an active stage
pXX  XX% of issues took at most this long
n    issues counted

How to use: jirastat cycle-time help
Terms: jirastat help stages · metrics
```

### throughput

Resolved issues per ISO week across the window (the `issues` column), empty weeks included and partial weeks at either end left out, with the mean, standard deviation, minimum, maximum and coefficient of variation of the weekly counts. `--group-by month` counts per whole calendar month instead; any other grouping gives one series per group.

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

```text
Reworked issues (resolved 2025-01-01 → 2025-04-01)

 key     summary           type    status   reopens   back-transitions   rework
 ──────────────────────────────────────────────────────────────────────────────
 ABC-3   Summary of ABC…   Bug     Done           1                  0        1
 ABC-4   Summary of ABC…   Story   Done           0                  1        1
 ABC-5   Summary of ABC…   Story   Done           0                  1        1

Rework totals

 key                value
 ────────────────────────
 issues                 5
 reworked               3
 share%              60.0
 reopens                1
 back-transitions       2

rework  reopens + back-transitions
share%  reworked / issues

How to use: jirastat rework help
Terms: jirastat help stages · metrics
```

### status-time

For each status: how many issues visited it, the median and p85 days per issue, and its share of the total time. Intervals end at `resolved`, or now for open issues.

```sh
jirastat status-time --filter clean
```

### issues

The issues behind any number, with every derived field. Pass the same options as the metric to see its issues.

```sh
jirastat issues --where "cycle_time > 2w" --format csv > slow.csv
```

### forecast

How many weeks a number of items takes, and how much a deadline allows, from a Monte Carlo replay of weekly throughput. Each simulated week draws the resolved count of one past week; 10,000 futures run with a fixed seed, so reruns agree.

```sh
jirastat forecast --epic ABC-100
jirastat forecast --epic ABC-100 --growth
jirastat forecast --items 46 --start 2027-01-11 --deadline 2027-03-21
```

The first lines answer in words. With a deadline the first one starts with a verdict, in bold: **On track** when the chance of finishing every item by then is 85% or more, **At risk** from 50%, **Off track** below 50%:

```
Off track for 2027-03-21: 0.1% chance of all 23 items
By then: 85% sure of at least 10 done
All 23 done: 50% by 2027-05-09, 85% by 2027-05-23
```

With `--growth`, work that joins faster than it is done gets the reason and a pace to aim for in place of the dates:

```
23 items: not done at this pace
New work: 1.9 a week. Closed: 1.4 a week.
To finish in a year, close about 2.3 a week.
```

Each row of the table reads as a chance: an 85% `chance%` row gives the weeks and the finish date by which 85% of the simulated futures are done, for 50, 70, 85 and 95%. The finish date is the last day of the last week, and a deadline counts its own day. With `--deadline` it adds the items done by then and, under the table, `all done%`, the chance of finishing every item. `--items` defaults to the open issues that match the filters, and `--start` to now. History is the whole ISO weeks in `--since`/`--until`, the last 90 days by default, filtered like the items. Weeks before the synced data stay out of it, and an `--until` after today is an error that suggests `--deadline`, since those weeks have not happened. A `history:` note gives the weeks, the slowest and busiest week and the mean: check it before you trust the table, because in a 12-week history one busy week shows up in about one draw in twelve. The forecast assumes the team keeps its pace. Without `--growth` it also assumes that no new work joins the items, and its last note says so. With `--growth`, each simulated week also adds what joined the work in the same past week it drew: the issues created that match the filters, or with `--epic`, the issues that joined the epic minus those that left it, by membership, among the issues the other filters pick. An issue moved out of the epic counts as leaving. When the filters name `status`, growth reads each issue's status as it was at the time, from its change history: an issue joins when its status starts to match and leaves when it stops. Under `--where "status != Backlog"`, an issue filed in Backlog joins the week it moves out, one still in Backlog never joins, and one moved back to Backlog leaves. With `--epic`, an issue is in the work while it is in the epic and its status matches. Other fields, such as `assignee` and `labels`, keep their current value. A `new work:` note marks a forecast whose growth follows status. The headline then reads `All 23 + growth: …`, a `growth:` note gives the slowest and busiest week and the mean, and JSON adds `meta.joined`. The Inputs table adds `joined/week`, `finishes%`, the share of futures that finish within 10 years, and `year pace`, the done-per-week pace that empties the work in about a year: the mean that joined a week plus the items over 52 weeks. `year pace` is arithmetic on the means, not simulated. When the 50% row has no date, the headline says why instead of printing dates: that the work is not done at this pace, what joins and what gets closed a week, and `year pace`; the table, all dashes, the Inputs table and the legend's terms are left out, and one note gives the slowest and busiest week of what was closed and what joined. With `--deadline` the table keeps only its `chance%` and `by deadline` columns, under the same short notes. JSON always has every field. When only surer rows have no date, a line under the dates gives `finishes%`. An epic's first weeks often hold its breakdown into issues, which reads as growth that will not repeat; start the history after it with `--since`. The forecast does not model holidays, so leave room for them; `jirastat growth` shows how much epics grew after work on them started. `jirastat help metrics` explains the numbers.

### growth

How much each epic grew: the issues it held when work on it started, how many joined and left since, and how many it holds now. Use it to adjust a forecast's item count. Each epic counts from its own work start; `--since` counts every epic from one date instead, and `--until` ends the count after that day.

```sh
jirastat growth
jirastat growth --epic ABC-100 --since 2026-10-01
```

```text
Scope growth (issues, since work started)

 epic      started      at start   added   removed   now   done   growth%   net/week
 ───────────────────────────────────────────────────────────────────────────────────
 ABC-100   2025-01-06          5       4         3     6      1      20.0        0.1
 ABC-200   2025-02-20          2       1         0     3      0      50.0        0.2

1 epic not started yet, left out
at start  members when work started, or at --since
added     issues that joined since then
removed   issues that left; a move counts in both epics
growth%   (added − removed) / at start
net/week  (added − removed) per week

How to use: jirastat growth help
Terms: jirastat help metrics
```

The filters pick the member issues, and work start comes from those issues only. `--epic` picks the epics to report by membership: an issue that left ABC-100 still counts in ABC-100's `removed`. An epic in which no issue has been active yet is left out, with a note, unless you pass `--since`. The command takes no `--by` or `--group-by`.

`growth` reads the moves from each issue's changelog (the `IssueParentAssociation` field) and sees only synced issues. An issue moved to an epic outside the synced issues counts as removed, and an issue that left the JQL leaves no trace. A parent counts as an epic when it is some synced issue's epic or a synced issue of type Epic.

### fields

The fields that `--where` accepts, with their types.

### config

The resolved configuration as a key/value table; long values wrap. See [Set Up a Profile](#set-up-a-profile) for what it shows. `--profile` picks the profile to show, and the `profile` row says whether it came from `--profile`, `JIRASTAT_PROFILE` or `default_profile`.

```text
Configuration

 key                value
 ──────────────────────────────────────────────────────────────
 config_file        /home/you/.config/jirastat/config.toml
 database           /home/you/.local/share/jirastat/team.duckdb
 profile            team, from default_profile
 site               https://example.atlassian.net
 email              you@example.com
 api_token          set, from the keyring
 jql                project = ABC
 changelog_source   bulk
 fields.team        customfield_NNNNN
 stages.blocked     queue
 filters            none
 synced             2025-04-01 00:00 UTC
```

## Filters

Filters come in three tiers, and all of them combine with `and`.

**Flags.** `--type`, `--epic` and `--assignee` match any of their repeated values. `--label` requires a label, and `--exclude-label` leaves one out; both repeat. A `--type` that no synced issue has is an error that lists the types there are, and `jirastat fields type` lists them with how many issues have each; `fields` does the same for `status`, `labels`, `assignee` and `epic`.

```sh
jirastat cycle-time --type Bug --type Story --exclude-label spike
```

**Expressions.** `--where` takes an expression over the fields that `jirastat fields` lists:

```sh
jirastat issues --where 'labels has backend and (cycle_time > 10d or reopens > 0)'
jirastat issues --where 'status in ("In Progress", "In Review") and age > 1w'
jirastat issues --where 'epic is empty and resolved is empty'
jirastat cycle-time --where 'created >= 2025-01-01 and not epic = ABC-100'
```

Comparisons are `field op value` with `=`, `!=`, `<`, `<=`, `>` or `>=`, plus `field in (a, b)`, `field not in (a, b)` and `field has value` for the multi-valued `labels`. `field is empty` matches an issue with no value in that field (no labels, for `labels`; unresolved, for `resolved`), and `field is not empty` the rest. Combine them with `and`, `or`, `not` and parentheses. Quote values that contain spaces. Matches on `type`, `status`, `assignee` and `epic` ignore case; label matches are exact. Durations are written `12h`, `3d` or `2w`; dates are `YYYY-MM-DD` or relative to now, such as `-30d`. An unknown field fails with the list of known fields.

**Named filters.** Store an expression under `[profiles.<name>.filters]` and apply it with `--filter`, which repeats:

```sh
jirastat throughput --filter clean --filter no-spikes
```

Named filters may not mention `assignee`; pass `--assignee` on the command line instead.

## Windows and Grouping

`--since` and `--until` take a date or a relative date. An `--until` date counts through the end of that day, and the title shows that day. The window applies to `resolved` for `cycle-time`, `throughput`, `rework` and `status-time`, and defaults to the last 90 days. `issues` applies a window only when you pass `--since` or `--until`. `aging` takes no window, and `growth` counts from each epic's work start unless you pass `--since`. `--by created|resolved|updated` moves the window to another date field. The default is 90 days, not everything synced, because a sync fetches a project's whole history. A `--since` before the first synced issue prints a warning, since nothing earlier exists to count.

`--group-by` takes one of `type`, `epic`, `label`, `assignee`, `week` or `month`. `week` uses ISO weeks and `month` calendar months of the window's date field, in UTC. An issue with several labels counts in each of its label groups, and the output notes how many issues did. Results are never grouped by assignee unless you ask.

## Output

| Option | Output |
|---|---|
| `--format table` (the default) | A table, with notes and a legend printed below it |
| `--format json`, or `--json` | `{"meta": {...}, "data": [...]}` |
| `--format csv` | The data rows only; notes go to stderr |

`--json` is short for `--format json`, so `--json --format csv` fails. Output stays a table when it goes to a pipe or a file. Ask for JSON or CSV explicitly.

`meta` holds the profile, the filter expression as applied, the window, `--by`, the grouping, counts and notes. Commands with a secondary table, such as the throughput statistics, put it in `meta.summary`.

Tables follow these rules:

- A title line names what the table shows, the unit and the window, such as `Cycle time (calendar days, resolved 2026-09-14 → 2026-12-13)`. In a narrow terminal the part in parentheses moves to its own line. A `--since` before the synced data shows as the day the data starts. Cells hold plain numbers with one decimal place, and `-` marks a missing value.
- Headers are short in the table, such as `cycle`, `flow eff%` and `share%`. JSON and CSV use the field names, such as `cycle_time`, `flow_efficiency` and `share`. Ratio columns show percent in the table and keep the stored fraction in JSON and CSV.
- Tables fit the terminal width. Keys, statuses, types, stages and numbers keep their full width. Only the `summary` column shrinks, and it ends in `…` when cut; `config` wraps its long values instead. When that is not enough, low-priority columns are left out, and a note says how many: `7 more columns in a wider terminal or with --format csv`. `issues` keeps `key`, `summary`, `status`, `cycle` and `age`, and leaves out the others in this order: `back-transitions`, `reopens`, `created`, `flow eff%`, `wait`, `active`, `stage`, `resolved`, `type`, `lead`.
- A single-row summary, such as the throughput statistics or the rework totals, prints as a key/value table.
- Below each table come the notes, a one-line legend for its abbreviations, and a pointer to the help pages, such as `jirastat help stages · metrics`.
- Rows with fewer than 5 issues are dimmed: their percentiles rest on one or two values.
- Styles come from one palette: cyan for what you type, bold for structure and verdicts, dim for rows not to trust. Color never says good or bad. Styles are off when the output is not a terminal or when `NO_COLOR` is set.

Errors and warnings go to stderr as `error: …` or `warning: …`, and name the command that fixes them when there is one. An option value jirastat cannot use reads `--group-by 'nope': choose one of …` or `--start 'friday': use a date such as 2027-01-11`.

## Querying the Store Directly

The store is a plain DuckDB file. Raw issues and changelogs live in `raw_issues` and `raw_changelogs`; derived data in `issues`, `issue_labels`, `transitions`, `field_changes`, `status_intervals`, `issue_metrics` and `epic_memberships`, one row per stay of an issue in an epic (`left_at` is empty while it stays). The `issue_view(now)` table macro joins them and adds `labels` and `age`:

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

More for contributors:

- [docs/architecture.md](docs/architecture.md): how data flows from Jira to a table, and where to make common changes.
- [docs/testing.md](docs/testing.md): the fake Jira, the golden dataset, and which output rules are tests.
- [docs/forecasting.md](docs/forecasting.md): how the forecast works and how to read it.
- [docs/cli-conventions.md](docs/cli-conventions.md): output, help and flag rules shared with ghstat.
- [docs/design.md](docs/design.md): the v1 plan and every later change to it.
- [AGENTS.md](AGENTS.md): which document to update with which change.

## Roadmap

- **Later.** GitHub pull request and review data as a second source, business-day durations, charts, and a web UI that reads the JSON output or the DuckDB file.
