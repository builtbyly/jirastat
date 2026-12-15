import inspect
import os
import shutil
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import replace
from datetime import datetime
from typing import Annotated, Any

import typer
from rich.console import Console
from rich.progress import (
    BarColumn,
    MofNCompleteColumn,
    Progress,
    ProgressColumn,
    SpinnerColumn,
    Task,
    TaskID,
    TextColumn,
    TimeElapsedColumn,
)
from rich.text import Text
from typer.core import TyperGroup

from jirastat import JirastatError, auth, clock, config, derive, output, style
from jirastat.config import CHANGELOG_SOURCES, ConfigError, Profile
from jirastat.filters.compile import compile_filter, parse_date
from jirastat.filters.fields import FIELDS
from jirastat.filters.options import Window, build_filter, build_window
from jirastat.jira.client import JiraClient, JiraError
from jirastat.metrics import (
    Metric,
    Result,
    aging,
    cycle,
    data_start,
    forecast,
    growth,
    issues,
    rework,
    status_time,
    throughput,
)
from jirastat.store import Store
from jirastat.sync import SyncReport, run_sync
from jirastat.topics import TOPICS, styled

DISCOVERED_FIELDS = {"team": "Team", "epic_link": "Epic Link"}
STATS_TERMS = [("pXX", "XX% of issues took at most this long"), ("n", "issues counted")]


def _legend(
    terms: list[tuple[str, str]], command: str, topics: tuple[str, ...] = ("stages", "metrics")
) -> str:
    """The notes under a table: an aligned list of its terms, then where to learn more,
    each line within 60 columns."""
    width = max((len(term) for term, _ in terms), default=0) + 2
    lines = [f"{term:<{width}}{meaning}" for term, meaning in terms]
    pointers = [
        f"How to use: jirastat {command} help",
        f"Terms: jirastat help {' · '.join(topics)}",
    ]
    return "\n".join([*lines, *([""] if lines else []), *pointers])


# Boxed, colored help reads well in a wide terminal; in a narrow one its equal-width columns
# squeeze the descriptions, so plain help takes over below this width.
WIDE_HELP_COLUMNS = 100


class _Group(TyperGroup):
    """Picks boxed or plain help for the terminal at hand, and accepts `jirastat COMMAND help`
    as well as `jirastat help COMMAND`: people try both orders."""

    def parse_args(self, ctx: Any, args: list[str]) -> list[str]:
        wide = shutil.get_terminal_size((160, 24)).columns >= WIDE_HELP_COLUMNS
        mode = "rich" if wide else None
        self.rich_markup_mode = mode
        for command in self.commands.values():
            command.rich_markup_mode = mode  # type: ignore[attr-defined]
        if len(args) == 2 and args[1] == "help" and args[0] in self.commands and args[0] != "help":
            args = [args[0], "--help"]
        return super().parse_args(ctx, args)


app = typer.Typer(
    cls=_Group,
    no_args_is_help=True,
    add_completion=False,
    help="Sync a Jira Cloud project into DuckDB and compute flow metrics offline.",
    epilog="Explain the terms: jirastat help stages · metrics · forecast",
)

ProfileOpt = Annotated[
    str | None,
    typer.Option(
        "--profile",
        metavar="NAME",
        help="Profile from the config. Default: $JIRASTAT_PROFILE, then default_profile.",
    ),
]
FormatOpt = Annotated[
    output.OutputFormat,
    typer.Option(
        "--format",
        metavar="table|json|csv",
        help="json is {meta, data}; csv is the rows, notes on stderr. Default: table.",
        show_default=False,
    ),
]
JsonOpt = Annotated[bool, typer.Option("--json", help="Same as --format json.")]
TypeOpt = Annotated[
    list[str] | None,
    typer.Option(
        "--type",
        metavar="TYPE",
        help="Issue type, such as Bug; `jirastat fields type` lists them. Repeat to match any.",
    ),
]
LabelOpt = Annotated[
    list[str] | None,
    typer.Option(
        "--label",
        metavar="LABEL",
        help="Require a label; repeat to require all. `jirastat fields labels` lists them.",
    ),
]
ExcludeLabelOpt = Annotated[
    list[str] | None,
    typer.Option(
        "--exclude-label", metavar="LABEL", help="Leave out a label; repeat to leave out each."
    ),
]
EpicOpt = Annotated[
    list[str] | None,
    typer.Option(
        "--epic", metavar="KEY", help="Parent epic key, such as ABC-100; repeat to match any."
    ),
]
AssigneeOpt = Annotated[
    list[str] | None,
    typer.Option(
        "--assignee",
        metavar="NAME",
        help="Assignee display name; repeat to match any. `jirastat fields assignee` lists them.",
    ),
]
SinceOpt = Annotated[
    str | None,
    typer.Option(
        "--since",
        metavar="WHEN",
        help="Window start: YYYY-MM-DD or relative, such as -30d. Default: 90 days before --until.",
    ),
]
UntilOpt = Annotated[
    str | None,
    typer.Option(
        "--until",
        metavar="WHEN",
        help="Window end, through that day: YYYY-MM-DD or relative. Default: now.",
    ),
]
ByOpt = Annotated[
    str | None,
    typer.Option(
        "--by",
        metavar="created|resolved|updated",
        help="The date the window applies to. Default: resolved.",
    ),
]
WhereOpt = Annotated[
    str | None,
    typer.Option(
        "--where",
        metavar="EXPR",
        help="Filter expression over the fields that `jirastat fields` lists.",
    ),
]
FilterOpt = Annotated[
    list[str] | None,
    typer.Option(
        "--filter",
        metavar="NAME",
        help="A filter named in the profile's filters table; repeat to require all.",
    ),
]
GroupByOpt = Annotated[
    str | None,
    typer.Option(
        "--group-by",
        metavar="type|epic|label|assignee|week|month",
        help="One block of rows per value. Default: no grouping.",
    ),
]


@contextmanager
def _reported_errors() -> Iterator[None]:
    try:
        yield
    except JirastatError as e:
        style.error(str(e))
        raise typer.Exit(1) from e


def _check_types(store: Store, types: list[str] | None) -> None:
    """A --type that no synced issue has is a typo or a type from another project: name
    the types there are, since the help cannot know them."""
    known = [r["type"] for r in store.rows('SELECT DISTINCT "type" FROM issues ORDER BY 1')]
    lowered = {str(t).lower() for t in known}
    unknown = [t for t in types or () if t.lower() not in lowered]
    if unknown:
        raise JirastatError(
            f"no synced issue has type {', '.join(unknown)}; "
            f"the types are {', '.join(str(t) for t in known if t)}"
        )


def _output_format(fmt: output.OutputFormat, as_json: bool) -> output.OutputFormat:
    if as_json and fmt not in (output.OutputFormat.TABLE, output.OutputFormat.JSON):
        raise JirastatError(f"--json and --format {fmt.value} disagree; pick one")
    return output.OutputFormat.JSON if as_json else fmt


@contextmanager
def _open_store(profile: Profile) -> Iterator[Store]:
    path = config.store_path(profile.name)
    if not path.exists():
        raise JirastatError(f"no data for profile {profile.name!r}; run `jirastat sync` first")
    with Store(path) as store:
        derive.ensure_current(store, profile.stages)
        yield store


def _metric_command(metric: Metric, view: output.View, windowed: bool = True):
    def command(
        profile: ProfileOpt = None,
        fmt: FormatOpt = output.OutputFormat.TABLE,
        as_json: JsonOpt = False,
        type_: TypeOpt = None,
        label: LabelOpt = None,
        exclude_label: ExcludeLabelOpt = None,
        epic: EpicOpt = None,
        assignee: AssigneeOpt = None,
        since: SinceOpt = None,
        until: UntilOpt = None,
        by: ByOpt = None,
        where: WhereOpt = None,
        filter_: FilterOpt = None,
        group_by: GroupByOpt = None,
    ) -> None:
        with _reported_errors():
            fmt = _output_format(fmt, as_json)
            prof = config.load_profile(profile)
            now = clock.now()
            expr = build_filter(
                types=type_ or (),
                labels=label or (),
                exclude_labels=exclude_label or (),
                epics=epic or (),
                assignees=assignee or (),
                filter_names=filter_ or (),
                named_filters=prof.filters,
                where=where,
            )
            flt = compile_filter(expr, now)
            window = build_window(since, until, by, now)
            with _open_store(prof) as store:
                _check_types(store, type_)
                window = _from_the_data(store, window)
                result = metric(store, flt, window, group_by, lambda: now)
            result.meta = {"profile": prof.name, **result.meta}
            output.render(result, fmt, view)

    if not windowed:
        # Offer an option only where it changes the output: a command without a window
        # takes no --since, --until or --by.
        signature = inspect.signature(command)
        kept = [p for p in signature.parameters.values() if p.name not in WINDOW_PARAMETERS]
        command.__signature__ = signature.replace(parameters=kept)  # type: ignore[attr-defined]
    return command


WINDOW_PARAMETERS = ("since", "until", "by")


METRIC_HELP: dict[str, tuple[str, str, bool]] = {
    # name: (short help, help with examples, whether a --since/--until window applies)
    "cycle": (
        "How long issues take, per metric.",
        """How long issues take: n, mean and percentiles of cycle,
lead, wait and active time, and flow efficiency.

\b
Examples
  jirastat cycle
  jirastat cycle --group-by type      per issue type
  jirastat cycle --since 2026-01-01 --until 2026-03-31
  jirastat cycle --epic ABC-100 --format csv
""",
        True,
    ),
    "throughput": (
        "Issues resolved per week.",
        """Issues resolved per ISO week, with how much it varies. Only whole
weeks (or months) count: a partial one at either end is left out.

\b
Examples
  jirastat throughput
  jirastat throughput --group-by month
  jirastat throughput --type Bug --since -180d
""",
        True,
    ),
    "aging": (
        "Open issues, oldest first.",
        """Open active issues ranked by age, marked against the
cycle time p50 and p85 of the last 90 days.

\b
Examples
  jirastat aging
  jirastat aging --assignee "Ana Diaz"
  jirastat aging --group-by label
""",
        False,
    ),
    "rework": (
        "Issues reopened or sent back.",
        """Issues with reopens or back-transitions, and their share.

\b
Examples
  jirastat rework
  jirastat rework --group-by type
  jirastat rework --by created      issues created in the window
""",
        True,
    ),
    "status-time": (
        "Time spent in each status.",
        """Time spent in each status: median, p85, total and share.

\b
Examples
  jirastat status-time
  jirastat status-time --group-by type
  jirastat status-time --where 'labels has backend'
""",
        True,
    ),
    "issues": (
        "The issues behind a number.",
        """The issues behind any number, with every derived field.
Pass the same options as the metric to see its issues.

\b
Examples
  jirastat issues --where 'cycle_time > 2w'
  jirastat issues --epic ABC-100 --format csv > abc.csv
  jirastat issues --since -30d      resolved in 30 days
""",
        True,
    ),
}


METRICS: dict[str, tuple[Metric, str, output.View]] = {
    "cycle": (
        cycle.run,
        "n, mean, p50, p85 and p95 of cycle, lead, wait and active time and flow efficiency.",
        output.View(
            "Cycle time",
            "calendar days",
            optional=("mean",),
            legend=_legend(STATS_TERMS, "cycle"),
        ),
    ),
    "throughput": (
        throughput.run,
        "Resolved issues per ISO week, with variation statistics.",
        output.View(
            "Throughput",
            "issues per {bucket}",
            summary_title="Variation across {bucket}s",
            legend=_legend(
                [
                    ("stdev", "standard deviation"),
                    ("cv", "stdev / mean; higher is less predictable"),
                ],
                "throughput",
            ),
        ),
    ),
    "aging": (
        aging.run,
        "Open active issues ranked by age against the cycle time p50/p85.",
        output.View(
            "Aging",
            "calendar days since first active",
            flex="summary",
            optional=("type", "summary"),
            legend=_legend(
                [
                    ("> p85", "older than the cycle p85 of the last 90 days"),
                    ("> p50", "older than the cycle p50 of the last 90 days"),
                ],
                "aging",
            ),
        ),
    ),
    "rework": (
        rework.run,
        "Share of issues with reopens or back-transitions.",
        output.View(
            "Reworked issues",
            flex="summary",
            optional=("type", "back_transitions", "reopens", "summary"),
            summary_title="Rework totals",
            summary_optional=("back_transitions", "reopens"),
            legend=_legend(
                [("rework", "reopens + back-transitions"), ("share%", "reworked / issues")],
                "rework",
            ),
        ),
    ),
    "status-time": (
        status_time.run,
        "Time spent in each status.",
        output.View(
            "Time in status",
            "calendar days",
            optional=("stage", "total_days", "median_days"),
            legend=_legend(
                [
                    ("p85", "85% of issues spent at most this long"),
                    ("share%", "share of all time in the status"),
                ],
                "status-time",
            ),
        ),
    ),
    "issues": (
        issues.run,
        "The issues behind any number, with every derived field.",
        output.View(
            "Issues",
            "calendar days",
            flex="summary",
            optional=(
                "back_transitions",
                "reopens",
                "created",
                "flow_efficiency",
                "wait_time",
                "active_time",
                "stage",
                "resolved",
                "type",
                "lead_time",
                "summary",
            ),
            legend=_legend([("-", "does not apply, such as age for a resolved issue")], "issues"),
        ),
    ),
}


@app.command(short_help="Create a profile.")
def init(
    profile: Annotated[
        str,
        typer.Option("--profile", metavar="NAME", help="Name of the profile to write."),
    ] = "default",
    site: Annotated[
        str | None,
        typer.Option("--site", metavar="URL", help="Such as https://example.atlassian.net."),
    ] = None,
    email: Annotated[
        str | None, typer.Option("--email", metavar="EMAIL", help="Atlassian account email.")
    ] = None,
    jql: Annotated[
        str | None,
        typer.Option("--jql", metavar="JQL", help="JQL that defines what is measured."),
    ] = None,
    save_token: Annotated[
        bool | None,
        typer.Option(
            "--save-token/--no-save-token",
            help="Save the API token to the keyring. Default: ask.",
            show_default=False,
        ),
    ] = None,
    fmt: FormatOpt = output.OutputFormat.TABLE,
    as_json: JsonOpt = False,
) -> None:
    """Create a profile: validate credentials, discover fields and statuses. Prompts for
    anything not given; the token comes from $JIRASTAT_API_TOKEN or a prompt.

    \b
    Examples
      jirastat init
      jirastat init --profile team --site https://example.atlassian.net
      jirastat init --jql 'project = ABC' --no-save-token
    """
    with _reported_errors():
        fmt = _output_format(fmt, as_json)
        site = _normalize_site(site or typer.prompt("Jira site", err=True))
        email = email or typer.prompt("Email", err=True)
        token = os.environ.get(auth.ENV_VAR) or typer.prompt("API token", hide_input=True, err=True)
        if save_token is None:
            save_token = typer.confirm("Save the token to the keyring?", default=True, err=True)
        jql = jql or typer.prompt("JQL", err=True)

        with JiraClient(site, email, token) as client:
            try:
                me = client.myself()
            except JiraError as e:
                if e.status in (401, 403):
                    raise JirastatError(
                        f"Jira rejected the credentials for {email} at {site}"
                    ) from e
                raise
            by_name = {f.get("name", "").lower(): f["id"] for f in reversed(client.fields())}
            statuses = client.statuses()

        try:
            existing = config.load_profile(profile)
        except ConfigError:
            existing = None
        made_default = config.save_profile(
            Profile(
                name=profile,
                site=site,
                email=email,
                jql=jql,
                changelog_source=existing.changelog_source if existing else "bulk",
                fields={
                    key: by_name[name.lower()]
                    for key, name in DISCOVERED_FIELDS.items()
                    if name.lower() in by_name
                },
                stages=existing.stages if existing else {},
                filters=existing.filters if existing else {},
            )
        )
        token_note = f"API token not saved; set {auth.ENV_VAR} before `jirastat sync`"
        if save_token:
            try:
                auth.save_token(email, token)
                token_note = "API token saved to the keyring"
            except auth.AuthError as e:
                style.warn(str(e))

        notes = [f"profile {profile!r} written to {config.config_path()}"]
        if made_default:
            notes.append(f"{profile!r} is the default profile")
        notes.append(token_note)
        notes.append("edit [profiles.<name>.stages] in the config to override a status's stage")
        rows = [
            {
                "status": s["name"],
                "category": s.get("statusCategory", {}).get("key"),
                "stage": derive.default_stage(s.get("statusCategory", {}).get("key")),
            }
            for s in sorted(statuses, key=lambda s: s["name"].lower())
        ]
        meta = {"profile": profile, "site": site, "user": me.get("displayName"), "notes": notes}
        output.render(Result(rows, meta), fmt, output.View("Statuses and their default stages"))


def _normalize_site(site: str) -> str:
    site = site.strip().rstrip("/")
    return site if site.startswith(("https://", "http://")) else f"https://{site}"


@app.command(short_help="Fetch issues into the store.")
def sync(
    profile: ProfileOpt = None,
    full: Annotated[
        bool, typer.Option("--full", help="Empty the store and fetch everything.")
    ] = False,
    changelog_source: Annotated[
        str | None,
        typer.Option(
            "--changelog-source",
            metavar="bulk|per-issue",
            help="How to fetch changelogs. Default: the profile's changelog_source.",
        ),
    ] = None,
    fmt: FormatOpt = output.OutputFormat.TABLE,
    as_json: JsonOpt = False,
) -> None:
    """Fetch issues and changelogs into the local store: only what changed since the last
    sync, unless --full.

    \b
    Examples
      jirastat sync
      jirastat sync --full                start over
      jirastat sync --profile team
    """
    with _reported_errors():
        fmt = _output_format(fmt, as_json)
        if changelog_source is not None and changelog_source not in CHANGELOG_SOURCES:
            raise JirastatError(f"--changelog-source must be one of {', '.join(CHANGELOG_SOURCES)}")
        prof = config.load_profile(profile)
        token = auth.get_token(prof.email)
        started = clock.now()
        with (
            Store(config.store_path(prof.name)) as store,
            JiraClient(prof.site, prof.email, token) as client,
            _sync_progress() as progress,
        ):
            report = run_sync(
                store,
                client,
                prof,
                full=full,
                changelog_source=changelog_source,
                progress=progress,
            )
        if fmt is output.OutputFormat.TABLE:
            typer.echo(_sync_summary(report, (clock.now() - started).total_seconds()))
            return
        notes = []
        if report.removed:
            noun = "issue" if report.removed == 1 else "issues"
            notes.append(f"removed {report.removed} {noun} no longer in scope")
        row = {
            "mode": "full" if report.full else "incremental",
            "fetched": report.fetched,
            "changelogs": report.changelogs,
            "removed": report.removed,
            "total": report.total,
        }
        output.render(
            Result([row], {"profile": prof.name, "notes": notes}), fmt, output.View("Sync")
        )


_status = Console(stderr=True)


def _average_rate(task: Task) -> float | None:
    elapsed = task.elapsed or 0
    return task.completed / elapsed if task.total and task.completed and elapsed >= 2 else None


class RateColumn(ProgressColumn):
    def render(self, task: Task) -> Text:
        rate = _average_rate(task)
        return Text(f"{rate:.0f} issues/s" if rate else "", style="progress.data.speed")


class TimeLeftColumn(ProgressColumn):
    def render(self, task: Task) -> Text:
        rate = _average_rate(task)
        if rate is None or task.total is None:
            return Text("")
        minutes, seconds = divmod(round((task.total - task.completed) / rate), 60)
        left = f"{minutes}m {seconds}s" if minutes else f"{seconds}s"
        return Text(f"{left} left", style="progress.remaining")


class _PhaseBar:
    """One bar on stderr for the sync phase in progress; a new phase replaces it."""

    def __init__(self, progress: Progress):
        self._progress = progress
        self._phase: str | None = None
        self._task: TaskID | None = None

    def __call__(self, phase: str, done: int, total: int | None) -> None:
        if phase != self._phase:
            if self._task is not None:
                self._progress.remove_task(self._task)
            self._phase, self._task = phase, self._progress.add_task(phase, total=total)
        self._progress.update(self._task, completed=done, total=total)


@contextmanager
def _sync_progress() -> Iterator[_PhaseBar]:
    with Progress(
        SpinnerColumn(),
        TextColumn("{task.description}"),
        BarColumn(),
        MofNCompleteColumn(),
        RateColumn(),
        TimeElapsedColumn(),
        TimeLeftColumn(),
        console=_status,
        transient=True,
        disable=not _status.is_terminal,
    ) as progress:
        yield _PhaseBar(progress)


def _sync_summary(report: SyncReport, seconds: float) -> str:
    minutes, rest = divmod(round(seconds), 60)
    took = f"{minutes}m {rest}s" if minutes else f"{rest}s"
    removed = f", {report.removed} removed" if report.removed else ""
    if report.full:
        issues = "issue" if report.fetched == 1 else "issues"
        entries = "entry" if report.changelogs == 1 else "entries"
        return (
            f"full sync: {report.fetched} {issues}, {report.changelogs} changelog {entries}"
            f"{removed} ({took})"
        )
    if not report.fetched and not report.removed:
        return f"up to date, {report.total} stored ({took})"
    return f"incremental sync: {report.fetched} updated, {report.total} stored{removed} ({took})"


for _name, (_metric, _, _view) in METRICS.items():
    _short, _help, _windowed = METRIC_HELP[_name]
    app.command(_name, help=_help, short_help=_short)(_metric_command(_metric, _view, _windowed))

FORECAST_TERMS = [("chance%", "share of the 10,000 simulated futures")]
DEADLINE_TERMS = [
    ("by deadline", "items done by then in that share of futures"),
    ("all done%", "futures that finish every item by then"),
]
GROWTH_TERMS = [
    ("joined/week", "issues joined minus left, mean per week"),
    ("finishes%", "futures that finish within 10 years"),
    ("year pace", "done a week to finish in about a year"),
]


def _forecast_view(deadline: bool, growth: bool) -> output.View:
    terms = [
        *FORECAST_TERMS,
        *(DEADLINE_TERMS if deadline else []),
        *(GROWTH_TERMS if growth else []),
    ]
    return output.View(
        "Forecast",
        "weeks, {items} items, resolved {history[since]:%Y-%m-%d} → {history[through]:%Y-%m-%d}",
        summary_title="Inputs",
        legend=_legend(terms, "forecast", ("forecast", "metrics")),
    )


@app.command("forecast", short_help="When the open work is likely done.")
def forecast_command(
    profile: ProfileOpt = None,
    fmt: FormatOpt = output.OutputFormat.TABLE,
    as_json: JsonOpt = False,
    items: Annotated[
        int | None,
        typer.Option(
            "--items",
            metavar="N",
            help="Items to finish. Default: open issues matching the filters.",
        ),
    ] = None,
    start: Annotated[
        str | None,
        typer.Option(
            "--start", metavar="DATE", help="When the work starts: YYYY-MM-DD. Default: now."
        ),
    ] = None,
    deadline: Annotated[
        str | None,
        typer.Option(
            "--deadline",
            metavar="DATE",
            help="Also say what is done by this date, YYYY-MM-DD, and the chance of all of it.",
        ),
    ] = None,
    growth: Annotated[
        bool,
        typer.Option(
            "--growth",
            help="Also replay how the work grew each history week: issues created, or with "
            "--epic, joined minus left.",
        ),
    ] = False,
    type_: TypeOpt = None,
    label: LabelOpt = None,
    exclude_label: ExcludeLabelOpt = None,
    epic: EpicOpt = None,
    assignee: AssigneeOpt = None,
    since: Annotated[
        str | None,
        typer.Option(
            "--since",
            metavar="WHEN",
            help="History start, never before the synced data. Default: 90 days before --until.",
        ),
    ] = None,
    until: Annotated[
        str | None,
        typer.Option(
            "--until", metavar="WHEN", help="History end, through that day. Default: now."
        ),
    ] = None,
    where: WhereOpt = None,
    filter_: FilterOpt = None,
) -> None:
    """When the open work is likely done, and what a deadline allows, from a replay of weekly
    throughput.

    \b
    Examples
      jirastat forecast --epic ABC-100
      jirastat forecast --epic ABC-100 --growth
      jirastat forecast --items 46 --deadline 2027-03-21
      jirastat forecast --items 46 --start 2027-01-11
      jirastat forecast --since 2026-08-09     longer history

    \b
    The history and the forecast sit on either side of today:
    ─────── past ────────── today ────────── future ──────▶
    --since ······· --until   │   --start ······ --deadline
    the weeks it learns from  │   the weeks it plays out

    \b
    How it works: jirastat help forecast.
    """
    with _reported_errors():
        fmt = _output_format(fmt, as_json)
        prof = config.load_profile(profile)
        now = clock.now()
        others = {
            "types": type_ or (),
            "labels": label or (),
            "exclude_labels": exclude_label or (),
            "assignees": assignee or (),
            "filter_names": filter_ or (),
            "named_filters": prof.filters,
            "where": where,
        }
        flt = compile_filter(build_filter(**others, epics=epic or ()), now)
        # Growth follows an epic by membership, so its filter leaves the epic out.
        replayed = (
            forecast.Growth(compile_filter(build_filter(**others), now), tuple(epic or ()))
            if growth
            else None
        )
        window = build_window(since, until, None, now)
        with _open_store(prof) as store:
            _check_types(store, type_)
            window = _from_the_data(store, window)
            result = forecast.run(
                store,
                flt,
                window,
                lambda: now,
                items=items,
                start=_forecast_date(start, "--start", now),
                deadline=_forecast_date(deadline, "--deadline", now),
                growth=replayed,
            )
        result.meta = {"profile": prof.name, **result.meta}
        output.render(result, fmt, _forecast_view(deadline is not None, growth))


GROWTH_VIEW = output.View(
    "Scope growth",
    "issues, {span}",
    optional=("done", "started", "net_per_week"),
    legend=_legend(
        [
            ("at start", "members when work started, or at --since"),
            ("added", "issues that joined since then"),
            ("removed", "issues that left; a move counts in both epics"),
            ("growth%", "(added − removed) / at start"),
            ("net/week", "(added − removed) per week"),
        ],
        "growth",
        ("metrics",),
    ),
)


@app.command("growth", short_help="How much each epic grew.")
def growth_command(
    profile: ProfileOpt = None,
    fmt: FormatOpt = output.OutputFormat.TABLE,
    as_json: JsonOpt = False,
    type_: TypeOpt = None,
    label: LabelOpt = None,
    exclude_label: ExcludeLabelOpt = None,
    epic: Annotated[
        list[str] | None,
        typer.Option(
            "--epic", metavar="KEY", help="Only this epic, such as ABC-100; repeat for several."
        ),
    ] = None,
    assignee: AssigneeOpt = None,
    since: Annotated[
        str | None,
        typer.Option(
            "--since",
            metavar="WHEN",
            help="Count from this date instead of each epic's work start.",
        ),
    ] = None,
    until: UntilOpt = None,
    where: WhereOpt = None,
    filter_: FilterOpt = None,
) -> None:
    """How much each epic grew: the issues it held when work on it started, how many
    joined and left since, and how many it holds now. Use it to adjust a forecast's item
    count.

    \b
    Examples
      jirastat growth
      jirastat growth --epic ABC-100
      jirastat growth --since 2026-10-01     from a date
      jirastat growth --where 'type != Bug'

    Work on an epic starts when one of its issues first goes active while in it. The
    filters pick the member issues. An issue moved to an epic outside the synced issues
    counts as removed; an issue that left the synced JQL leaves no trace.
    """
    with _reported_errors():
        fmt = _output_format(fmt, as_json)
        prof = config.load_profile(profile)
        now = clock.now()
        expr = build_filter(
            types=type_ or (),
            labels=label or (),
            exclude_labels=exclude_label or (),
            assignees=assignee or (),
            filter_names=filter_ or (),
            named_filters=prof.filters,
            where=where,
        )
        flt = compile_filter(expr, now)
        window = build_window(since, until, None, now)
        with _open_store(prof) as store:
            _check_types(store, type_)
            window = _from_the_data(store, window)
            result = growth.run(store, flt, window, lambda: now, epics=epic or ())
        result.meta = {"profile": prof.name, **result.meta}
        output.render(result, fmt, GROWTH_VIEW)


def _from_the_data(store: Store, window: Window) -> Window:
    """jirastat syncs a project's whole history, so an earlier --since finds nothing more:
    warn, and start the window, and its title, on the day the data starts."""
    first = data_start(store)
    if window.since is None or first is None or window.since >= first:
        return window
    style.warn(
        f"--since {window.since:%Y-%m-%d} is before the synced data, which starts {first:%Y-%m-%d}"
    )
    return replace(window, since=first.replace(hour=0, minute=0, second=0, microsecond=0))


def _forecast_date(text: str | None, flag: str, now: datetime) -> datetime | None:
    if text is None:
        return None
    value = parse_date(text, now)
    if value is None:
        raise JirastatError(f"{flag} expects YYYY-MM-DD, got {text!r}")
    return value


@app.command(short_help="Fields for --where, and their values.")
def fields(
    name: Annotated[
        str | None,
        typer.Argument(help="A text field, such as type, to list the values it has."),
    ] = None,
    profile: ProfileOpt = None,
    fmt: FormatOpt = output.OutputFormat.TABLE,
    as_json: JsonOpt = False,
) -> None:
    """The fields available to --where, with their types. With a field name, the values
    that field has in the synced issues, such as every issue type.

    \b
    Examples
      jirastat fields
      jirastat fields type
      jirastat fields status
      jirastat issues --where 'reopens > 0 and labels has api'
      jirastat issues --where 'epic is empty and resolved is empty'
    """
    with _reported_errors():
        fmt = _output_format(fmt, as_json)
        if name is not None:
            _field_values(name, profile, fmt)
            return
        rows = [
            {"name": f.name, "kind": f.kind, "type": f.type, "description": f.description}
            for f in FIELDS.values()
        ]
        notes = ["durations: 12h, 3d or 2w", "dates: YYYY-MM-DD, or relative such as -30d"]
        view = output.View("Fields for --where", flex="description", legend=_legend([], "fields"))
        output.render(Result(rows, {"notes": notes}), fmt, view)


def _field_values(name: str, profile: str | None, fmt: output.OutputFormat) -> None:
    """The values a text field has in the synced issues, most common first."""
    text = [f.name for f in FIELDS.values() if f.type in ("string", "multi")]
    if name not in text:
        raise JirastatError(f"{name!r} is not a text field; pick one of {', '.join(text)}")
    field = FIELDS[name]
    value = f"unnest({field.sql})" if field.type == "multi" else field.sql
    prof = config.load_profile(profile)
    with _open_store(prof) as store:
        rows = store.rows(
            f"SELECT value, count(*) AS issues FROM (SELECT {value} AS value "
            "FROM issue_view($1)) WHERE value IS NOT NULL AND value <> '' "
            "GROUP BY value ORDER BY issues DESC, value",
            [clock.now()],
        )
    legend = _legend([("issues", "synced issues with this value")], "fields")
    output.render(Result(rows, {"notes": []}), fmt, output.View(f"Values of {name}", legend=legend))


@app.command("help", short_help="Help for a command or topic.")
def help_command(
    ctx: typer.Context,
    name: Annotated[
        str | None,
        typer.Argument(help="A command such as cycle, or a topic: stages, metrics, forecast."),
    ] = None,
) -> None:
    """Show help for jirastat, for one command, or explain a topic: stages, metrics,
    forecast.

    \b
    Examples
      jirastat help cycle
      jirastat help stages
    """
    root = ctx.parent
    if name is None:
        typer.echo(root.get_help())
        raise typer.Exit()
    if name in TOPICS:
        Console(highlight=False).print(styled(name), end="")
        raise typer.Exit()
    target = root.command.get_command(root, name)
    if target is None:
        topics = ", ".join(TOPICS)
        style.error(f"no command or topic {name!r}; topics: {topics}; commands: jirastat help")
        raise typer.Exit(1)
    target.make_context(name, ["--help"], parent=root)
