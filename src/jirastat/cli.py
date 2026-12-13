import typer

app = typer.Typer(
    no_args_is_help=True,
    add_completion=False,
    help="Sync a Jira Cloud project into DuckDB and compute flow metrics offline.",
)


@app.command()
def init() -> None:
    """Create a profile: validate credentials, discover fields and statuses."""


@app.command()
def sync() -> None:
    """Fetch issues and changelogs into the local store."""


@app.command()
def cycle() -> None:
    """Cycle and lead time percentiles, wait vs active time, flow efficiency."""


@app.command()
def throughput() -> None:
    """Resolved issues per ISO week."""


@app.command()
def aging() -> None:
    """Open active issues ranked by age against the cycle time p50/p85."""


@app.command()
def rework() -> None:
    """Share of issues with reopens or back-transitions."""


@app.command("status-time")
def status_time() -> None:
    """Time spent in each status."""


@app.command()
def issues() -> None:
    """The issues behind any number."""


@app.command()
def fields() -> None:
    """The fields available to --where and --group-by."""
