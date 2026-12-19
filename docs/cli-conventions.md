# CLI conventions for ghstat and jirastat

ghstat (GitHub pull request flow) and jirastat (Jira issue flow) are sibling tools. They follow the same command-line conventions, so that a reader of one can read the other. Each repository keeps an identical copy of this file: change both copies together, and change the code and tests of both tools with them.

Each rule gives the reason it exists, most of them from a complaint about an earlier version. Where a test guards a rule, the rule names it. A rule without a test is enforced by review.

## Tables

**Fit an 80-column terminal, and never cut a number, a key or a header.** Numeric columns and identifier columns (a pull request number, an issue key, a status) keep their full width. At most one free-text column, such as a title or a summary, takes the space left over and ends in `…` when it is too long. Why: Rich squeezed every column at once, and headers such as `rev…` and `cyc…` made the tables unreadable.
Tests: `test_tables_fit_an_80_column_terminal_without_cutting_numbers` (ghstat), `test_tables_fit_an_80_column_terminal_without_cutting_numbers_keys_or_headers` (jirastat). Both run every table command.

**Drop low-priority columns instead of squeezing them, and say so.** Each command lists its optional columns in the order they drop. Directly under the table, a note says `N more columns in a wider terminal or with --format csv`. Why: per-item lists, such as `prs` and `issues`, carry more fields than any terminal shows. Summaries belong in the terminal; the full list belongs in CSV.

**Light borders.** `box.SIMPLE_HEAD`: a rule under the header and nothing else, no edge padding, and Rich's default colors only. Only the palette (below) names styles, so the output follows the terminal theme, respects `NO_COLOR` and stays plain in a pipe.

**One palette, in each tool's `style.py`.** Bold cyan for what you type, bold for structure, dim for rows not to trust, bold red for the `error:` prefix, yellow for the `warning:` prefix. Every style repeats something the text says, so plain output loses nothing. New styling takes a name from that file, never an inline color.

**Three widths: 100+, 80 and 60 columns.** Tables never cut a number and drop columns in a fixed order; notes and help pages fit 60 columns; `--help` uses Typer's boxed panels at 100 columns or more and plain text below.

**Help pages use two styles.** Bold for titles, headings and the terms you scan for; cyan for what you type, every `ghstat …` command and `--flag`, as Typer's own `--help` shows options. No color carries a judgment. Why: past two styles, color decorates instead of guiding.

**Dim what is not to be trusted.** A row with `n` below 5 is dimmed, with the note `dim: under 5 PRs; percentiles rest on one or two of them`, and only in a color terminal. Dimming, not green and red: traffic-light colors read as good and bad, not as trust, and fail for colorblind readers. The `n` column keeps the meaning where there is no style. Why: an area with 2 pull requests printed p95 with the same weight as one with 12.

**Say a verdict in words, in bold.** A forecast's headline starts with its verdict, `On track`, `At risk` or `Off track`, in bold. Color never says good or bad: green and red read as a judgment the tool cannot stand behind, and they vanish for colorblind readers, in a pipe and under `NO_COLOR`. Why: a forecast that says a deadline will slip has to be impossible to miss, and bold words do that everywhere.

**A title line names what, the unit and the window.** The title is its own left-aligned line above the table, in the form `What (unit, window)`: `Cycle time (working hours, since 2026-09-13)`, `Throughput (issues per week, resolved 2026-09-14 → 2026-12-13)`. Units live in the title, not in the cells. A table that mixes units adds a `unit` column. Why: a number without its unit and period is not readable on its own. Rich's own table title is centered and wraps to the table's width, so it is not used. A title wider than the terminal breaks before its parenthesis, so the window stays on one line. When the window starts before the synced data, the title names where the data starts, since nothing earlier is counted.

**Cells.** One decimal place for floats. `-` for a value that is missing or does not apply. Ratios are percent numbers under a header ending in `%` (`share%`, `flow eff%`), while JSON and CSV keep the stored values. Short headers appear in the table only (`#`, `rounds`, `cum%`); JSON and CSV use the full field names.

**Duration statistics have one row per metric.** The columns are `n`, `mean` and the percentiles (`p50`, `p85`, `p95` by default), then `unit`. Why: the same five numbers answer the same questions for every metric. `n` says whether a row is trustworthy, `mean` serves capacity planning, `p50` describes normal flow, `p85` serves commitments and `p95` finds outliers.

**Key/value tables for single records.** A summary with one value per field, such as totals or the resolved configuration, prints as two columns, `key` and `value`. A long value wraps instead of being cut.

**Show a column only when it carries information.** For example, `repo` appears only when the report covers several repositories.

**Naming.** Durations are singular (`review`, `cycle`, `age`) and counts are plural (`rounds`, `reopens`, `issues`). Commands that list things are plural (`prs`, `reviewers`, `issues`). A command that does the same job in both tools has the same name (`sync`, `cycle-time`, `throughput`, `forecast`, `config`, `help`). A renamed command keeps its old name as a hidden alias, so old commands still work.

## Notes, legends and help

**Lead with the answer when a command answers a question.** One to three plain lines go between the title and the table, such as `Off track for 2027-03-21: 0.1% chance of finishing all 23 items`. The table below holds the detail. CSV prints these lines on stderr with the notes. Why: a forecast table of confidence levels left the reader to work out what it meant for their deadline.

**Below each table, in this order:** the hidden-columns note, notes about the data (what was left out and why), the legend, then the help pointer. Each prints on one line at 80 columns, with Rich markup off. Why: Rich silently ate `[coding]` in a note, and wrapped notes read as broken output.

**A legend explains every abbreviation in plain words.** One line, such as `pXX: XX% of PRs took at most this long · n: PRs counted`. Legends and notes are part of the table view only: JSON never carries them as text in the data, and CSV prints notes on stderr. Why: "what is n?" and "what does take less mean?".

**Jargon stays, and the glossary explains it.** Metric names follow the industry (pickup, cycle time, flow efficiency). Each stats table ends with one pointer line, `Terms explained: <tool> help <topic> · <tool> help <topic>`. Why: in-table explanations, such as a pipeline line or a from → to column, crowded the tables and still left the names unclear.

**Examples in a command's help:** real commands two spaces in, a comment of a few words starting at column 44, and a command too long for one line continued under its first option. Every line of a help page fits 60 columns.
Tests: `test_every_help_page_fits_60_columns` (jirastat).

**A `help` command, besides `--help`.** `<tool> help` prints the overview. `<tool> help COMMAND` matches `COMMAND --help`. `<tool> help TOPIC` prints a glossary page. An unknown name exits 1 with `error: no command or topic 'x'; topics: …; commands: <tool> help`. `help` is registered last, so it lists last. Topics: ghstat has `phases` and `stats`, and jirastat has `stages` and `metrics`.

## Options and output formats

**`--format table|json|csv`, with `--json` as a plain short form.** Table is the default. `--json --format csv` fails with `error: --json and --format csv disagree; pick one`. Output never switches format on its own when piped.
Tests: `test_json_flag_matches_format_json` (ghstat); the `--format` tests in `tests/test_cli_output.py` (jirastat).

**Each option's help names its default.** Typer's `[default: table]` for a literal value, `; default: …` in words otherwise, and Typer's `[env var: …]` when an env var sets it. A command in option help is written plainly, without backticks: `; jirastat fields type lists them`.

**JSON is for programs.** It holds the full field names and the stored values. jirastat's JSON is `{"meta": …, "data": [...]}`, with the window, filters and notes in `meta`.

**`--config FILE` and `--db FILE` go before the command,** with `GHSTAT_CONFIG` and `GHSTAT_DB`, or `JIRASTAT_CONFIG` and `JIRASTAT_DB`, as env vars. Every command honors both, and `--help` shows each with its env var and default. jirastat's `--db` defaults to the profile's own store, shown as `PROFILE.duckdb`. Why: a second setup, for another team or a test, needs no edited files, and both tools find their files the same way.

**Profiles and defaults cut typing.** The config holds a default scope or profile, so the bare command works. `config` shows what was resolved, as a key/value table: the files, the scope or profile, and every setting. It never prints a secret; jirastat says whether the API token is set and where it comes from.

**The default window is the data you have, with one difference.** ghstat starts where its synced data starts. jirastat syncs a project's whole history, years of it, so its default is the last 90 days. In both, an earlier `--since` prints `warning: --since X is before the synced data, which starts Y`, and a per-week history leaves out weeks before the synced data. A forecast refuses an `--until` after today and names its deadline flag instead. Why: a week that was never synced, or has not happened yet, would count as a week with nothing done.

**A window can close.** `--until` takes the same forms as `--since` and counts through the end of that day; the title then names both ends: `2026-08-09 to 2026-12-09`. Why: a number quoted in a planning post has to reproduce later.

**Named slices live in the config.** ghstat's `[areas]` maps a name to path globs, used by `--area NAME` and `--group-by area`. An item in two slices counts in each; an item in none counts under `other`. Why: retyping paths per command makes reports disagree.

## Sync

**One summary line per sync,** such as `acme/api: 839 fetched, 1516 skipped of 2355 updated since …` or `full sync: 196 issues, 2714 changelog entries (12s)`. Durations of a minute or more read `1m 12s`.

**A progress display while fetching,** on stderr: spinner, short label, bar, M/N, average rate after 2 seconds (the instant rate spikes), elapsed time, and time left only when there is an estimate. It disappears when done and is off when stderr is not a terminal. Why: a slow silent sync was "a terrible DevX", and an estimate that only kept growing was worse than none.

## Errors and warnings

**On stderr, lowercase, naming the fix.** `error: …` exits 1. `warning: …` continues. Both name the command that fixes the problem when there is one, such as ``run `jirastat sync` first``. An option value the tool cannot use reads `--slowest 'x': choose one of …` or `--start 'friday': use a date such as 2027-01-11`. Typer's own usage errors keep Typer's format.

## Wording

Plain words before shorthand, and lead with the fact. When a tool asks the user something, it describes the effect, not an internal term.
