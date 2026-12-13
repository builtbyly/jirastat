from collections.abc import Iterator
from contextlib import contextmanager
from typing import Annotated

import typer

from jirastat import JirastatError, clock, config, derive, output
from jirastat.config import Profile
from jirastat.filters.compile import compile_filter
from jirastat.filters.options import build_filter, build_window
from jirastat.metrics import Metric, aging, cycle, issues, rework, status_time, throughput
from jirastat.store import Store

app = typer.Typer(
    no_args_is_help=True,
    add_completion=False,
    help="Sync a Jira Cloud project into DuckDB and compute flow metrics offline.",
)

ProfileOpt = Annotated[
    str | None,
    typer.Option(
        "--profile", help="Profile to use. Default: $JIRASTAT_PROFILE, then default_profile."
    ),
]
JsonOpt = Annotated[bool, typer.Option("--json", help="Print {meta, data} as JSON.")]
CsvOpt = Annotated[bool, typer.Option("--csv", help="Print data rows as CSV; notes go to stderr.")]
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
        typer.echo(f"error: {e}", err=True)
        raise typer.Exit(1) from e


def _format(json_: bool, csv_: bool) -> str:
    if json_ and csv_:
        raise JirastatError("choose one of --json and --csv")
    return "json" if json_ else "csv" if csv_ else "table"


@contextmanager
def _open_store(profile: Profile) -> Iterator[Store]:
    path = config.store_path(profile.name)
    if not path.exists():
        raise JirastatError(f"no data for profile {profile.name!r}; run `jirastat sync` first")
    with Store(path) as store:
        derive.ensure_current(store, profile.stages)
        yield store


def _metric_command(metric: Metric):
    def command(
        profile: ProfileOpt = None,
        json_: JsonOpt = False,
        csv_: CsvOpt = False,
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
            fmt = _format(json_, csv_)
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
            output.render(result, fmt)

    return command


METRICS: dict[str, tuple[Metric, str]] = {
    "cycle": (cycle.run, "Cycle and lead time percentiles, wait vs active time, flow efficiency."),
    "throughput": (throughput.run, "Resolved issues per ISO week, with variation statistics."),
    "aging": (aging.run, "Open active issues ranked by age against the cycle time p50/p85."),
    "rework": (rework.run, "Share of issues with reopens or back-transitions."),
    "status-time": (status_time.run, "Time spent in each status."),
    "issues": (issues.run, "The issues behind any number, with every derived field."),
}


@app.command()
def init(profile: ProfileOpt = None, json_: JsonOpt = False, csv_: CsvOpt = False) -> None:
    """Create a profile: validate credentials, discover fields and statuses."""


@app.command()
def sync(profile: ProfileOpt = None, json_: JsonOpt = False, csv_: CsvOpt = False) -> None:
    """Fetch issues and changelogs into the local store."""


for _name, (_metric, _help) in METRICS.items():
    app.command(_name, help=_help)(_metric_command(_metric))


@app.command()
def fields(json_: JsonOpt = False, csv_: CsvOpt = False) -> None:
    """The fields available to --where."""
