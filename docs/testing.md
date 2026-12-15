# Testing jirastat

This document is for engineers adding or changing tests. It says how the suite replaces Jira, where the expected numbers come from, and which output rules are tests.

## Run the Suite

```sh
uv run ruff check . && uv run ruff format --check src tests && uv run pytest -q
```

The suite needs no network and no Jira account, and runs in about 30 seconds.

## How Jira Is Replaced

`tests/fixtures.py` builds fake issues and a fake Jira:

- `make_issue(key, created, type, labels, transitions, ...)` returns an issue with its JSON and changelog. `transitions` are `(date, from_status, to_status)`; `changes` are edits to other fields, as `(date, field, from, to)`. A move between epics is `(date, "IssueParentAssociation", from_key, to_key)`, with `None` for no parent; when the last `to_key` is an epic, pass it as `epic` too, so the issue's current epic agrees with its changelog.
- `FakeJira` serves those issues through respx: search with paging, bulk and per-issue changelogs, statuses, fields and `myself`. Set `changed` to make an incremental search return only some keys, and `bulk_status` to make the bulk changelog endpoint fail.
- `build_store(path, issues)` runs a real `run_sync` against `FakeJira` into a DuckDB file, so every metric test goes through sync and derive as the real tool does.

`tests/conftest.py` isolates every test, automatically: config and data go to a temporary `XDG_CONFIG_HOME` and `XDG_DATA_HOME`, the keyring is in memory, `JIRASTAT_PROFILE`, `JIRASTAT_API_TOKEN`, `JIRASTAT_CONFIG` and `JIRASTAT_DB` are unset, and `COLUMNS` is 200. The help shows `--config` and `--db` defaults computed at import, but a command resolves an unset option when it runs, so the temporary directories apply. The `golden_env` fixture saves a `team` profile over the golden dataset and freezes the clock at `GOLDEN_NOW`; the `cli` fixture invokes the Typer app.

## The Golden Dataset

`golden_issues()` in `tests/fixtures.py` holds a small set of issues, each written to exercise one case: straight flow, a reopen, a back-transition, a blocked stage override, open and aged work, an issue that never became active. A comment above each issue gives its expected times. The clock is `GOLDEN_NOW`, 2025-04-01.

Expected numbers are worked out by hand from those comments, not copied from the tool's output. A comment above a group of tests says which issues land where, for example which ISO week each resolution falls in. When a change moves a number, recompute it by hand and update the comment and the test together.

## Test Layers

| File | Covers |
|---|---|
| `test_filters.py` | The `--where` parser and compiler, the shared flags, windows |
| `test_client.py`, `test_changelog.py` | HTTP paging, retries, both changelog sources |
| `test_sync.py`, `test_cli_sync.py` | Full and incremental sync, removed issues, the sync summary and progress |
| `test_derive.py` | Stages, transitions, status intervals, per-issue times, rebuilds |
| `test_metrics.py`, `test_forecast.py` | Each metric's numbers and notes over the golden dataset. `test_forecast.py` also builds `moves_issues()`, moves in and out of an epic, for the growth the forecast replays, and `status_issues()` and `status_moves_issues()`, status changes without and with an epic, for growth under a filter on status |
| `test_growth.py` | Epic memberships and scope growth, over its own dataset of epic moves, `growth_issues()`, with the expected numbers worked out in its comments |
| `test_cli_output.py` | Tables, JSON, CSV, notes, legends, help, colors and widths |
| `test_cli_init.py`, `test_config.py`, `test_auth.py` | Profiles, the config file, the token |
| `test_cli_config.py` | The global `--config` and `--db` options and their env vars, for every command that reads a store, and the `config` command: its rows, where the profile and the token come from, and that it never prints the token |
| `test_smoke.py` | Every command runs |
| `test_no_company_data.py` | No real site, custom field ID or other company data in any tracked file |

## Output Rules Are Tests

Most rules in [cli-conventions.md](cli-conventions.md) have a test in `test_cli_output.py`, run over every table command:

- Tables fit 60 and 80 columns without cutting a number, a key or a header.
- Notes, legends and help topics fit 60 columns.
- Rows under 5 issues are dimmed; the verdict is bold and never red, yellow or green; nothing is styled under `NO_COLOR` or in a pipe.
- `CMD help` and `help CMD` match `CMD --help`, and help shows examples, placeholders and defaults.
- Every help page fits 60 columns.

Typer's `CliRunner` forces help to 80 columns, so tests that check help at another width run jirastat in a subprocess: `help_in_a_terminal` for one page, and one subprocess for every page in `test_every_help_page_fits_60_columns`. Typer vendors its own Click, so tests must not `import click`.

## Adding a Test

1. Write the test first and watch it fail.
2. Prefer the golden dataset. When a case needs its own issue, build it with `make_issue` and `build_store(tmp_path / "s.duckdb", [issue])`, as in `test_derive.py`.
3. Use `example.atlassian.net` and keys like `ABC-1`. Never a real site, project or field ID.
4. Assert on what the user sees (a header, a note, a number), not on internals the output does not show.

## Checking Against Real Data

The tests cannot read a real store. After a change to output or numbers, install the working copy and run the changed command on real data:

```sh
uv tool install --force .
jirastat <command> ...
```

Keep the output out of the repository: it holds company data.
