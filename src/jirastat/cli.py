import os
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import datetime
from typing import Annotated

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

from jirastat import JirastatError, auth, clock, config, derive, output, style
from jirastat.config import CHANGELOG_SOURCES, ConfigError, Profile
from jirastat.filters.compile import compile_filter, parse_date
from jirastat.filters.fields import FIELDS
from jirastat.filters.options import build_filter, build_window
from jirastat.jira.client import JiraClient, JiraError
from jirastat.metrics import (
    Metric,
    Result,
    aging,
    cycle,
    forecast,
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


app = typer.Typer(
    no_args_is_help=True,
    add_completion=False,
    help="Sync a Jira Cloud project into DuckDB and compute flow metrics offline.",
    epilog="Explain the terms: jirastat help stages · metrics · forecast",
)

ProfileOpt = Annotated[
    str | None,
    typer.Option(
        "--profile", help="Profile to use. Default: $JIRASTAT_PROFILE, then default_profile."
    ),
]
FormatOpt = Annotated[
    output.OutputFormat,
    typer.Option("--format", help="table, json ({meta, data}) or csv (rows; notes on stderr)."),
]
JsonOpt = Annotated[bool, typer.Option("--json", help="Same as --format json.")]
TypeOpt = Annotated[list[str] | None, typer.Option("--type", help="Issue type. Repeatable.")]
LabelOpt = Annotated[list[str] | None, typer.Option("--label", help="Require a label. Repeatable.")]
ExcludeLabelOpt = Annotated[
    list[str] | None, typer.Option("--exclude-label", help="Leave out a label. Repeatable.")
]
EpicOpt = Annotated[list[str] | None, typer.Option("--epic", help="Parent epic key. Repeatable.")]
AssigneeOpt = Annotated[
    list[str] | None, typer.Option("--assignee", help="Assignee display name. Repeatable.")
]
SinceOpt = Annotated[
    str | None, typer.Option("--since", help="Window start: YYYY-MM-DD or relative, e.g. -30d.")
]
UntilOpt = Annotated[
    str | None, typer.Option("--until", help="Window end (exclusive). Default: now.")
]
ByOpt = Annotated[
    str | None,
    typer.Option("--by", help="Date field of the window: created, resolved or updated."),
]
WhereOpt = Annotated[
    str | None, typer.Option("--where", help="Filter expression. See `jirastat fields`.")
]
FilterOpt = Annotated[
    list[str] | None, typer.Option("--filter", help="Named filter from the profile. Repeatable.")
]
GroupByOpt = Annotated[
    str | None,
    typer.Option("--group-by", help="One of type, epic, label, assignee, week, month."),
]


@contextmanager
def _reported_errors() -> Iterator[None]:
    try:
        yield
    except JirastatError as e:
        style.error(str(e))
        raise typer.Exit(1) from e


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


def _metric_command(metric: Metric, view: output.View):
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
                result = metric(store, flt, window, group_by, lambda: now)
            result.meta = {"profile": prof.name, **result.meta}
            output.render(result, fmt, view)

    return command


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


@app.command()
def init(
    profile: Annotated[
        str, typer.Option("--profile", help="Name of the profile to write.")
    ] = "default",
    site: Annotated[
        str | None, typer.Option("--site", help="e.g. https://example.atlassian.net")
    ] = None,
    email: Annotated[str | None, typer.Option("--email", help="Atlassian account email.")] = None,
    jql: Annotated[
        str | None, typer.Option("--jql", help="JQL that defines what is measured.")
    ] = None,
    save_token: Annotated[
        bool | None,
        typer.Option("--save-token/--no-save-token", help="Save the API token to the keyring."),
    ] = None,
    fmt: FormatOpt = output.OutputFormat.TABLE,
    as_json: JsonOpt = False,
) -> None:
    """Create a profile: validate credentials, discover fields and statuses."""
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


@app.command()
def sync(
    profile: ProfileOpt = None,
    full: Annotated[
        bool, typer.Option("--full", help="Empty the store and fetch everything.")
    ] = False,
    changelog_source: Annotated[
        str | None,
        typer.Option("--changelog-source", help="bulk or per-issue. Default: the profile's."),
    ] = None,
    fmt: FormatOpt = output.OutputFormat.TABLE,
    as_json: JsonOpt = False,
) -> None:
    """Fetch issues and changelogs into the local store."""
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


for _name, (_metric, _help, _view) in METRICS.items():
    app.command(_name, help=_help)(_metric_command(_metric, _view))

FORECAST_TERMS = [("confidence%", "futures that finish within these weeks")]
DEADLINE_TERMS = [
    ("by deadline", "items done by then in that share of futures"),
    ("chance%", "futures that finish every item by then"),
]


def _forecast_view(deadline: bool) -> output.View:
    terms = FORECAST_TERMS + (DEADLINE_TERMS if deadline else [])
    return output.View(
        "Forecast",
        "weeks, {items} items, resolved {history[since]:%Y-%m-%d} → {history[until]:%Y-%m-%d}",
        summary_title="Inputs",
        legend=_legend(terms, "forecast", ("forecast", "metrics")),
    )


@app.command("forecast")
def forecast_command(
    profile: ProfileOpt = None,
    fmt: FormatOpt = output.OutputFormat.TABLE,
    as_json: JsonOpt = False,
    items: Annotated[
        int | None,
        typer.Option("--items", help="Items to finish. Default: open issues matching the filters."),
    ] = None,
    start: Annotated[
        str | None, typer.Option("--start", help="When the work starts: YYYY-MM-DD. Default: now.")
    ] = None,
    deadline: Annotated[
        str | None,
        typer.Option("--deadline", help="Also forecast what is done by this date: YYYY-MM-DD."),
    ] = None,
    type_: TypeOpt = None,
    label: LabelOpt = None,
    exclude_label: ExcludeLabelOpt = None,
    epic: EpicOpt = None,
    assignee: AssigneeOpt = None,
    since: Annotated[
        str | None, typer.Option("--since", help="History start. Default: 90 days before --until.")
    ] = None,
    until: Annotated[
        str | None, typer.Option("--until", help="History end (exclusive). Default: now.")
    ] = None,
    where: WhereOpt = None,
    filter_: FilterOpt = None,
) -> None:
    """Weeks to finish a number of items, and what a deadline allows, from weekly throughput."""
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
        window = build_window(since, until, None, now)
        with _open_store(prof) as store:
            result = forecast.run(
                store,
                flt,
                window,
                lambda: now,
                items=items,
                start=_forecast_date(start, "--start", now),
                deadline=_forecast_date(deadline, "--deadline", now),
            )
        result.meta = {"profile": prof.name, **result.meta}
        output.render(result, fmt, _forecast_view(deadline is not None))


def _forecast_date(text: str | None, flag: str, now: datetime) -> datetime | None:
    if text is None:
        return None
    value = parse_date(text, now)
    if value is None:
        raise JirastatError(f"{flag} expects YYYY-MM-DD, got {text!r}")
    return value


@app.command()
def fields(fmt: FormatOpt = output.OutputFormat.TABLE, as_json: JsonOpt = False) -> None:
    """The fields available to --where."""
    with _reported_errors():
        fmt = _output_format(fmt, as_json)
        rows = [
            {"name": f.name, "kind": f.kind, "type": f.type, "description": f.description}
            for f in FIELDS.values()
        ]
        notes = ["durations: 12h, 3d or 2w", "dates: YYYY-MM-DD, or relative such as -30d"]
        view = output.View("Fields for --where", flex="description", legend=_legend([], "fields"))
        output.render(Result(rows, {"notes": notes}), fmt, view)


@app.command("help")
def help_command(
    ctx: typer.Context,
    name: Annotated[
        str | None,
        typer.Argument(help="A command such as cycle, or a topic: stages, metrics, forecast."),
    ] = None,
) -> None:
    """Show help for jirastat, for one command, or explain a topic: stages, metrics, forecast."""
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
