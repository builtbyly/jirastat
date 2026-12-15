# jirastat Architecture

This document is for engineers changing jirastat's code. It shows where each job lives, how data flows from Jira to a table, and where to make common changes. For what the tool measures, read the [README](../README.md); for how its output looks, read [cli-conventions.md](cli-conventions.md); for the original plan and every later change to it, read [design.md](design.md).

## Three Stages

`jirastat sync` is the only command that talks to Jira. It stores each issue and changelog as raw JSON in a local DuckDB file. A derive step turns that raw JSON into tables of issues, transitions and per-issue times. Every other command reads those tables offline.

```
              sync                           derive                     metric commands
Jira REST ─────────▶ jira ─▶ sync ─▶ raw_* ════▶ issues, transitions, ════▶ filters ─▶ metrics ─▶ output
                    (client,        (DuckDB      status_intervals,          (parse,     (SQL over   (table,
                     changelog)      file)       issue_metrics,              compile)    issue_view) json, csv)
                                                 epic_memberships
```

Raw and derived data are separate so that a change in how jirastat reads the JSON needs no new sync. A derive hash in `sync_state` covers the stage overrides and `DERIVE_VERSION`; any command that opens the store rebuilds the derived tables when the hash changes.

## Modules

| Module | Job |
|---|---|
| `cli.py` | Typer commands, options, help text, legends, and the `config` and `help` commands. `main`, the root callback, resolves the global `--config` and `--db` into a `Paths` in `ctx.obj`, which every command reads its files from. Wires the others together; holds no metric logic. |
| `config.py` | Profiles in the config file the caller names (by default `~/.config/jirastat/config.toml`), and each profile's default store path under `~/.local/share/jirastat/`. Writes with tomlkit, in place, so comments survive. |
| `auth.py` | The API token: `JIRASTAT_API_TOKEN`, else the keyring; `token_source` says which, without the token, for `config`. |
| `clock.py` | `now()`, the one place tests freeze time. |
| `jira/client.py` | HTTP to Jira Cloud: search with paging, statuses, fields, retries on 429 and 503. |
| `jira/changelog.py` | Two ways to fetch changelogs: `bulk` (one call per batch of issues) and `per-issue`. |
| `sync.py` | Full or incremental sync, removal of issues that left the JQL, the summary report. |
| `store.py` | The DuckDB schema, transactions and the `issue_view(now)` table macro that metrics read. |
| `derive.py` | SQL that rebuilds the derived tables from raw JSON: stages, transitions, status intervals, per-issue times, and `epic_memberships`, one row per stay of an issue in an epic, from its `IssueParentAssociation` changes. |
| `filters/` | `--where` expressions: `parser.py` parses, `fields.py` lists the fields, `compile.py` turns them into SQL with parameters and records the fields they name, `options.py` turns the shared flags into a filter and a `Window`. |
| `metrics/` | One module per command. `__init__.py` holds `select()`, which applies a filter, a window and a grouping to `issue_view`, plus shared notes and `base_meta`. Each `run()` returns a `Result` of rows and meta. |
| `metrics/forecast.py` | The Monte Carlo forecast; see [forecasting.md](forecasting.md). With `--growth` it also counts, per history week, the stays in the work that start and end in it: from each issue's creation on or, with `--epic`, its stays in `epic_memberships`; when the filter names `status`, only while the status in `status_intervals` matched. It uses the same week buckets as throughput (`throughput.per_bucket`). |
| `metrics/growth.py` | Scope growth per epic over `epic_memberships`: the issues at work start, the joins and leaves since, the issues now. `--epic` picks epics by membership here, so it is not part of the filter. |
| `output.py` | Renders a `Result` as a table, JSON or CSV. A `View` says how a command reads as a table: title, unit, the column that shrinks or wraps, the columns that drop. |
| `style.py` | The palette: one Rich style per job. |
| `topics.py` | The glossary pages behind `jirastat help TOPIC`. |

## Sync

1. Read the Jira timezone and the status list.
2. Without a store, with a changed JQL or with `--full`, fetch every issue. Otherwise fetch issues updated since the last sync started, minus `CURSOR_OVERLAP` (5 minutes).
3. Fetch the changelogs of the fetched issues.
4. On an incremental sync, list the IDs still in the JQL and delete stored issues that are not.
5. In one transaction: write the raw rows, replace `statuses` and `sync_state`, and rebuild the derived tables.

## A Metric Command

1. `cli._metric_command` reads the profile from the config file in `ctx.obj` and builds a filter (`filters.options.build_filter`) and a window (`build_window`).
2. It opens the store, the one `--db` names or else the profile's, which rebuilds the derived tables if they are out of date, and warns when `--since` is before the synced data.
3. The metric's `run()` calls `metrics.select()`, which returns a CTE over `issue_view` with one row per issue and group. The metric adds its own SQL and returns a `Result`.
4. `output.render` prints the `Result` with the command's `View`.

## Where to Make Common Changes

| Change | Where |
|---|---|
| A new field for `--where` | `filters/fields.py`, and the column in `store.issue_view` if it is new |
| A new per-issue time | `derive.py` (`issue_metrics`), `store.py` (schema), then bump `DERIVE_VERSION` |
| A new metric command | a module in `metrics/`, a `View` and an entry in `cli.METRICS` and `cli.METRIC_HELP`, a topic line in `topics.py`. A command whose options differ from the shared set gets its own function, as `cli.forecast_command` and `cli.growth_command` do |
| A column header, percent column or drop order | `output.TABLE_HEADERS`, `output.PERCENT`, the command's `View.optional` |
| A style | `style.py`; nothing else names a color |
| A global option, given before the command | `cli.main` and `cli.Paths`; commands read it from `ctx.obj` |
| A row of `jirastat config` | `cli.show_config` |
| How a status maps to a stage | `derive.stage_of`; the profile's `[stages]` overrides it |

## Constraints That Shape the Code

- **Raw JSON is the source of truth.** Derived tables are rebuilt, never patched, so a fix to `derive.py` reaches old data. Bump `DERIVE_VERSION` when the derived tables change for the same raw input.
- **No company data in the repository.** Sites, custom field IDs, team IDs and project keys live only in the user's config. `tests/test_no_company_data.py` scans every tracked file.
- **The clock is injected.** Metrics take a `clock` and never call `datetime.now()`, so tests freeze time with `GOLDEN_NOW`.
- **ghstat is a sibling.** Output, help and flags follow [cli-conventions.md](cli-conventions.md), which ghstat keeps an identical copy of.
