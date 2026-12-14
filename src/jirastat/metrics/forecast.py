"""Monte Carlo forecast from weekly throughput: how many weeks a number of items takes,
and how many items a deadline allows. Each simulated week draws one week of history."""

import math
import random
import statistics
from collections.abc import Callable
from dataclasses import replace
from datetime import datetime, timedelta

from jirastat import JirastatError
from jirastat.clock import Clock
from jirastat.filters.compile import Compiled
from jirastat.filters.options import Window
from jirastat.metrics import Result, base_meta, data_start, last_days, select, throughput
from jirastat.store import Store

CONFIDENCES = (0.5, 0.7, 0.85, 0.95)
TRIALS = 10_000
SEED = 0  # fixed, so a rerun on the same data prints the same forecast
MAX_WEEKS = 520
ROUGH_BELOW_WEEKS = 8
SCOPE_NOTE = "assumes no new work joins the items; scope usually grows"
VERDICTS = {"on_track": "On track", "at_risk": "At risk", "off_track": "Off track"}
ON_TRACK, AT_RISK = 0.85, 0.5  # a commitment holds at 85%; under 50% a miss is likelier


class ForecastError(JirastatError):
    pass


def weeks_to_finish(
    samples: list[int], *, items: int, trials: int, rng: random.Random
) -> list[int | None]:
    """Per simulated future, the weeks until `items` are done; None past MAX_WEEKS."""
    return [_weeks_until(samples, items, rng.choice) for _ in range(trials)]


def _weeks_until(samples: list[int], items: int, draw: Callable[[list[int]], int]) -> int | None:
    done = weeks = 0
    while done < items:
        if weeks == MAX_WEEKS:
            return None
        done += draw(samples)
        weeks += 1
    return weeks


def items_within(samples: list[int], *, weeks: int, trials: int, rng: random.Random) -> list[int]:
    """Per simulated future, the items done in `weeks` weeks."""
    return [sum(rng.choice(samples) for _ in range(weeks)) for _ in range(trials)]


def within(weeks: list[int | None], confidence: float) -> int | None:
    """The fewest weeks that at least `confidence` of the futures finish in."""
    ordered = sorted(weeks, key=lambda w: math.inf if w is None else w)
    return ordered[math.ceil(confidence * len(ordered)) - 1]


def at_least(items: list[int], confidence: float) -> int:
    """The most items that at least `confidence` of the futures reach."""
    ordered = sorted(items)
    return ordered[len(ordered) - math.ceil(confidence * len(ordered))]


def verdict(chance: float) -> str:
    """On track at the commitment level, off track when missing is likelier than not."""
    if chance >= ON_TRACK:
        return "on_track"
    return "at_risk" if chance >= AT_RISK else "off_track"


def finish_text(finish: datetime | None) -> str:
    return "not in 10 years" if finish is None else f"by {finish:%Y-%m-%d}"


def run(
    store: Store,
    flt: Compiled,
    window: Window,
    clock: Clock,
    *,
    items: int | None,
    start: datetime | None,
    deadline: datetime | None,
) -> Result:
    now = clock()
    start = start or now
    if items is not None and items < 0:
        raise ForecastError(f"--items must be 0 or more, got {items}")
    if deadline is not None and deadline <= start:
        raise ForecastError(
            f"--deadline {deadline:%Y-%m-%d} must come after the start {start:%Y-%m-%d}"
        )
    last_day = window.through or window.until
    if last_day is not None and last_day.date() > now.date():
        raise ForecastError(
            f"--until {last_day:%Y-%m-%d} is after today: it ends the history the forecast "
            f"learns from; for a deadline, use --deadline {last_day:%Y-%m-%d}"
        )
    if window.until is not None and window.until > now:
        # --until today: the history still ends now.
        window = replace(window, until=now, through=None)
    recent = last_days(window, now)
    assert recent.since is not None and recent.until is not None
    first = data_start(store)
    clamped = first is not None and first > recent.since
    # Weeks before the synced data would read as weeks with nothing resolved.
    history = _whole_weeks(max(recent.since, first) if first else recent.since, recent.until)
    samples = [r["issues"] for r in throughput.run(store, flt, history, None, clock).rows]
    if not any(samples):
        raise ForecastError(
            f"no issues resolved {history.since:%Y-%m-%d} → {history.until:%Y-%m-%d} "
            "match the filters; widen --since or loosen the filters"
        )

    meta = base_meta(flt, window, "resolved", None)
    meta["window"] = None
    meta["history"] = {
        "since": history.since,
        "until": history.until,
        "through": history.until - timedelta(days=1),
    }
    meta["samples"] = samples
    meta["notes"].append(
        f"history: {len(samples)} weeks from {history.since:%Y-%m-%d}, "
        f"{min(samples)}-{max(samples)} a week, mean {statistics.fmean(samples):.1f}"
    )
    if clamped:
        meta["notes"].append(f"history starts with the synced data, {history.since:%Y-%m-%d}")
    meta["trials"], meta["seed"] = TRIALS, SEED
    if items is None:
        items = _open_items(store, flt, now)
        meta["notes"].append(f"{items} items: open issues matching the filters")
    if len(samples) < ROUGH_BELOW_WEEKS:
        meta["notes"].append(f"only {len(samples)} weeks of history; treat the forecast as rough")

    rng = random.Random(SEED)
    weeks = weeks_to_finish(samples, items=items, trials=TRIALS, rng=rng)
    rows = []
    for confidence in CONFIDENCES:
        needed = within(weeks, confidence)
        # The last day of the last week, so "by" a date includes that day.
        finish = None if needed is None else start + timedelta(weeks=needed, days=-1)
        rows.append({"chance": confidence, "weeks": needed, "finish": finish})

    summary = {
        "items": items,
        "start": start,
        "history_weeks": len(samples),
        "per_week": statistics.fmean(samples),
    }
    if deadline is not None:
        # The deadline day itself counts, as a finish date does.
        days = (deadline.date() - start.date()).days + 1
        deadline_weeks = days // 7
        if deadline_weeks < 1:
            raise ForecastError(
                f"--deadline {deadline:%Y-%m-%d} leaves no whole week after the start, "
                f"{start:%Y-%m-%d}"
            )
        if days % 7:
            meta["notes"].append(
                f"deadline: {deadline_weeks} whole weeks; the {days % 7} days after are left out"
            )
        reached = items_within(samples, weeks=deadline_weeks, trials=TRIALS, rng=rng)
        for row, confidence in zip(rows, CONFIDENCES, strict=True):
            row["by_deadline"] = min(at_least(reached, confidence), items)
        finished = sum(1 for w in weeks if w is not None and w <= deadline_weeks)
        summary |= {
            "deadline": deadline,
            "deadline_weeks": deadline_weeks,
            "chance_all": finished / TRIALS,
        }
    meta["headline"] = _headline(items, rows, deadline, summary.get("chance_all"))
    if deadline is not None:
        meta["verdict"] = verdict(summary["chance_all"])
    meta["summary"] = [summary]
    meta["items"] = meta["counts"]["items"] = items
    meta["notes"].append(SCOPE_NOTE)
    return Result(rows, meta)


def _headline(
    items: int, rows: list[dict], deadline: datetime | None, chance: float | None
) -> list[str]:
    """The answer in words, before the table: the deadline verdict, then the finish dates."""
    by_confidence = {row["chance"]: row for row in rows}
    lines = []
    if deadline is not None and chance is not None:
        label = f"{VERDICTS[verdict(chance)]} for {deadline:%Y-%m-%d}"
        if items == 0:
            return [f"{label}: nothing left to finish"]
        lines += [
            f"{label}: {chance * 100:.1f}% chance of all {items} items",
            f"By then: 85% sure of at least {by_confidence[0.85]['by_deadline']} done",
        ]
    elif items == 0:
        return ["Nothing left to finish"]
    lines.append(
        f"All {items} done: 50% {finish_text(by_confidence[0.5]['finish'])}, "
        f"85% {finish_text(by_confidence[0.85]['finish'])}"
    )
    return lines


def _whole_weeks(start: datetime, end: datetime) -> Window:
    """The ISO weeks (Monday to Monday) that lie wholly between start and end."""
    since = _monday(start)
    if since < start:
        since += timedelta(weeks=1)
    until = _monday(end)
    if until <= since:
        raise ForecastError(
            f"the history {start:%Y-%m-%d} → {end:%Y-%m-%d} holds no whole week; widen --since"
        )
    return Window(since, until, "resolved")


def _monday(moment: datetime) -> datetime:
    day = moment.replace(hour=0, minute=0, second=0, microsecond=0)
    return day - timedelta(days=day.weekday())


def _open_items(store: Store, flt: Compiled, now: datetime) -> int:
    selection = select(
        flt, now, window=None, group_by=None, date_field="resolved", where="resolved IS NULL"
    )
    return selection.scalar(store, "SELECT count(*) FROM selected")
