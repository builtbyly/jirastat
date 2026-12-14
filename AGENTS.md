# Agent notes for jirastat

Before changing anything a user sees (tables, notes, legends, help, flags, sync output or error messages), read [docs/cli-conventions.md](docs/cli-conventions.md). ghstat keeps an identical copy: update both copies, and both tools, together.

## Keep the documents current

The documents in `docs/` describe the code as it is, not as it was planned. Update them in the same change as the code:

| When you change | Update |
|---|---|
| a command, an option or its default | the command's help and Examples in `cli.py`, `README.md` (Commands, Filters, Windows and Grouping) |
| what a number means or how it is counted | `README.md` (Metrics and the command's section), the matching topic in `src/jirastat/topics.py` |
| behavior the v1 plan describes differently | a row in the deviations table of `docs/design.md`; the plan above it stays as written |
| a config key | `README.md` (Set Up a Profile) and what `jirastat init` writes |
| a module's job, the store schema, or a module added or removed | `docs/architecture.md` (Modules, Where to Make Common Changes) |
| the fixtures, the test harness or a rule a test enforces | `docs/testing.md` |
| the forecast's method or output | `docs/forecasting.md` and `topics.FORECAST` |
| a lesson that applies to any CLI | `~/dev/brain/cli-design-lessons.md`, shared with ghstat |

Before finishing, run the checks in `docs/testing.md` and check that every path, command and flag a changed document names still exists.
