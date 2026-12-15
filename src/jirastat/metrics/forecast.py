"""Monte Carlo forecast from weekly throughput: how many weeks a number of items takes,
and how many items a deadline allows. Each simulated week draws one week of history, and
replays what was done in it and, with growth, what joined the work in it."""

import math
import random
import statistics
from collections.abc import Callable
from dataclasses import dataclass, replace
from datetime import datetime, timedelta

from jirastat import JirastatError
from jirastat.clock import Clock
from jirastat.filters.compile import Compiled, Params
from jirastat.filters.options import Window
from jirastat.metrics import Result, Selection, base_meta, data_start, last_days, select, throughput
from jirastat.store import Store

CONFIDENCES = (0.5, 0.7, 0.85, 0.95)
TRIALS = 10_000
SEED = 0  # fixed, so a rerun on the same data prints the same forecast
MAX_WEEKS = 520
ROUGH_BELOW_WEEKS = 8
SCOPE_NOTE = "assumes no new work joins; --growth replays how it grew"
STATUS_NOTE = "new work: an issue joins when its status starts to match"
VERDICTS = {"on_track": "On track", "at_risk": "At risk", "off_track": "Off track"}
ON_TRACK, AT_RISK = 0.85, 0.5  # a commitment holds at 85%; under 50% a miss is likelier


class ForecastError(JirastatError):
    pass


@dataclass(frozen=True)
class Week:
    """One week of history: the items done in it, and the net that joined the work, which
    is negative when more left than joined."""

    done: int
    joined: int


@dataclass(frozen=True)
class Growth:
    """What the forecast replays as growth. Without epics, each issue `flt` picks joins when
    it is created. With epics, their memberships among the issues `flt` picks: `flt` leaves
    the epics out, so an issue that left them still counts as leaving. When `flt` names
    status, an issue is in the work only while the status it had then matched."""

    flt: Compiled
    epics: tuple[str, ...] = ()

    @property
    def by_status(self) -> bool:
        return "status" in self.flt.fields


def weeks_to_finish(
    past: list[Week], *, items: int, trials: int, rng: random.Random
) -> list[int | None]:
    """Per simulated future, the weeks until nothing is left of `items` and what joined
    them; None past MAX_WEEKS."""
    return [_weeks_until(past, items, rng.choice) for _ in range(trials)]


def _weeks_until(past: list[Week], items: int, draw: Callable[[list[Week]], Week]) -> int | None:
    left, weeks = items, 0
    while left > 0:
        if weeks == MAX_WEEKS:
            return None
        week = draw(past)
        left += week.joined - week.done
        weeks += 1
    return weeks


def items_within(
    past: list[Week], *, items: int, weeks: int, trials: int, rng: random.Random
) -> list[int]:
    """Per simulated future, the items done in `weeks` weeks: at most the items and what
    joined them in that future, and never below zero."""
    return [_done_within(past, items, weeks, rng.choice) for _ in range(trials)]


def _done_within(
    past: list[Week], items: int, weeks: int, draw: Callable[[list[Week]], Week]
) -> int:
    drawn = [draw(past) for _ in range(weeks)]
    existed = items + sum(week.joined for week in drawn)
    return min(sum(week.done for week in drawn), max(existed, 0))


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
    growth: Growth | None = None,
) -> Result:
    now = clock()
    start = start or now
    if items is not None and items < 0:
        raise ForecastError(f"--items {items}: use 0 or more")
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
    done = [r["issues"] for r in throughput.run(store, flt, history, None, clock).rows]
    if not any(done):
        raise ForecastError(
            f"no issues resolved {history.since:%Y-%m-%d} → {history.until:%Y-%m-%d} "
            "match the filters; widen --since or loosen the filters"
        )
    joined = _joined(store, growth, history, now) if growth else [0] * len(done)
    past = [Week(d, j) for d, j in zip(done, joined, strict=True)]

    meta = base_meta(flt, window, "resolved", None)
    meta["window"] = None
    meta["history"] = {
        "since": history.since,
        "until": history.until,
        "through": history.until - timedelta(days=1),
    }
    meta["samples"] = done
    meta["growth"] = growth is not None
    meta["joined"] = joined if growth else None
    filter_notes = list(meta["notes"])
    meta["notes"].append(
        f"history: {len(done)} weeks from {history.since:%Y-%m-%d}, "
        f"{min(done)}-{max(done)} a week, mean {statistics.fmean(done):.1f}"
    )
    if clamped:
        meta["notes"].append(f"history starts with the synced data, {history.since:%Y-%m-%d}")
    if growth:
        meta["notes"].append(
            f"growth: {min(joined)} to {max(joined)} joined a week, "
            f"mean {statistics.fmean(joined):.1f}"
        )
    status_notes = [STATUS_NOTE] if growth and growth.by_status else []
    meta["notes"] += status_notes
    meta["trials"], meta["seed"] = TRIALS, SEED
    if items is None:
        items = _open_items(store, flt, now)
        meta["notes"].append(f"{items} items: open issues matching the filters")
    rough = [f"only {len(past)} weeks of history; treat the forecast as rough"]
    if len(past) < ROUGH_BELOW_WEEKS:
        meta["notes"] += rough

    rng = random.Random(SEED)
    weeks = weeks_to_finish(past, items=items, trials=TRIALS, rng=rng)
    rows = []
    for confidence in CONFIDENCES:
        needed = within(weeks, confidence)
        # The last day of the last week, so "by" a date includes that day.
        finish = None if needed is None else start + timedelta(weeks=needed, days=-1)
        rows.append({"chance": confidence, "weeks": needed, "finish": finish})

    summary = {
        "items": items,
        "start": start,
        "history_weeks": len(past),
        "per_week": statistics.fmean(done),
    }
    if growth:
        summary["joined_per_week"] = statistics.fmean(joined)
        summary["finishes"] = sum(1 for w in weeks if w is not None) / TRIALS
        # Arithmetic on the means: what joins in 52 weeks plus the items, over 52 weeks.
        summary["year_pace"] = summary["joined_per_week"] + items / 52
    deadline_notes: list[str] = []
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
            deadline_notes.append(
                f"deadline: {deadline_weeks} whole weeks; the {days % 7} days after are left out"
            )
            meta["notes"] += deadline_notes
        reached = items_within(past, items=items, weeks=deadline_weeks, trials=TRIALS, rng=rng)
        for row, confidence in zip(rows, CONFIDENCES, strict=True):
            row["by_deadline"] = at_least(reached, confidence)
        finished = sum(1 for w in weeks if w is not None and w <= deadline_weeks)
        summary |= {
            "deadline": deadline,
            "deadline_weeks": deadline_weeks,
            "chance_all": finished / TRIALS,
        }
    meta["headline"] = _headline(rows, summary, meta["growth"])
    # Work that outgrows the pace: the headline gives the means, so the table view keeps
    # only what adds to it, the weekly ranges and how much history to trust.
    meta["brief"] = growth is not None and rows[0]["weeks"] is None
    if meta["brief"]:
        meta["notes"] = [
            *filter_notes,
            f"closed {min(done)} to {max(done)} a week, "
            f"new work {min(joined)} to {max(joined)} a week",
            *status_notes,
            *(rough if len(past) < ROUGH_BELOW_WEEKS else []),
            *deadline_notes,
        ]
    if deadline is not None:
        meta["verdict"] = verdict(summary["chance_all"])
    meta["summary"] = [summary]
    meta["items"] = meta["counts"]["items"] = items
    if not growth:
        meta["notes"].append(SCOPE_NOTE)
    return Result(rows, meta)


def _headline(rows: list[dict], summary: dict, growth: bool) -> list[str]:
    """The answer in words, before the table: the deadline verdict, then the finish dates.
    When most futures never finish, the paces behind that and the one that finishes in a
    year take the dates' place."""
    by_confidence = {row["chance"]: row for row in rows}
    items, deadline = summary["items"], summary.get("deadline")
    lines = []
    if deadline is not None:
        chance = summary["chance_all"]
        label = f"{VERDICTS[verdict(chance)]} for {deadline:%Y-%m-%d}"
        if items == 0:
            return [f"{label}: nothing left to finish"]
        work = f"{items} + growth" if growth else f"{items} items"
        lines += [
            f"{label}: {chance * 100:.1f}% chance of all {work}",
            f"By then: 85% sure of at least {by_confidence[0.85]['by_deadline']} done",
        ]
    elif items == 0:
        return ["Nothing left to finish"]
    work = f"{items} + growth" if growth else f"{items} done"
    if growth and by_confidence[0.5]["weeks"] is None:
        return [
            *lines,
            f"{items} items: not done at this pace",
            f"New work: {summary['joined_per_week']:.1f} a week. "
            f"Closed: {summary['per_week']:.1f} a week.",
            f"To finish in a year, close about {summary['year_pace']:.1f} a week.",
        ]
    lines.append(
        f"All {work}: 50% {finish_text(by_confidence[0.5]['finish'])}, "
        f"85% {finish_text(by_confidence[0.85]['finish'])}"
    )
    if growth and any(row["weeks"] is None for row in rows):
        lines.append(f"{summary['finishes'] * 100:.1f}% chance it is done within 10 years")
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


def _joined(store: Store, growth: Growth, history: Window, now: datetime) -> list[int]:
    """Per week of the history, bucketed as throughput is: the stays that start in it
    minus the stays that end in it. A stay is a time an issue is in the work, its left_at
    NULL while it still is: from its creation on; with a filter on status, while its status
    matches; with epics, only while it is in one of them too."""
    if growth.by_status:
        selection, stays = _status_stays(growth.flt, now)
    else:
        selection = select(growth.flt, now, window=None, group_by=None, date_field="created")
        stays = "SELECT issue_id, created AS joined, NULL::TIMESTAMPTZ AS left_at FROM selected"
    if growth.epics:
        selection, (epics,) = selection.extend([epic.lower() for epic in growth.epics])
        # The overlap of each stay with each membership; least() skips a NULL end.
        stays = f"""
            SELECT
                issue_id,
                greatest(s.joined, m.joined) AS joined,
                least(s.left_at, m.left_at) AS left_at
            FROM ({stays}) s
            JOIN epic_memberships m USING (issue_id)
            WHERE list_contains({epics}::VARCHAR[], lower(m.epic))
                AND greatest(s.joined, m.joined)
                    < coalesce(least(s.left_at, m.left_at), 'infinity'::TIMESTAMPTZ)
        """
    events = f"""
        WITH stays AS ({stays})
        SELECT NULL AS group_key, joined AS moment, 1 AS n FROM stays
        UNION ALL
        SELECT NULL, left_at, -1 FROM stays WHERE left_at IS NOT NULL
    """
    rows = throughput.per_bucket(store, selection, history, "week", None, events)
    return [row["issues"] for row in rows]


def _status_stays(flt: Compiled, now: datetime) -> tuple[Selection, str]:
    """Each issue's status intervals, `matches` when the filter picks the issue with that
    interval's status, and the stays they add up to: from each change into matching to the
    next change out of it. The current interval takes the status the issue has now, as the
    items and the resolved counts do, and every other field keeps its current value."""
    params = Params(flt.params)
    intervals = f"""
        SELECT issue_id, started, ended, coalesce(({flt.sql}), false) AS matches
        FROM (
            SELECT
                v.* REPLACE (CASE WHEN s.ended IS NULL THEN v.status ELSE s.status END AS status),
                s.started,
                s.ended
            FROM issue_view({params.add(now)}) v
            JOIN status_intervals s USING (issue_id)
        )
    """
    timeline = "PARTITION BY issue_id ORDER BY started, ended NULLS LAST"
    stays = f"""
        SELECT issue_id, joined, left_at
        FROM (
            SELECT issue_id, matches, started AS joined, lead(started) OVER ({timeline}) AS left_at
            FROM (SELECT *, lag(matches, 1, false) OVER ({timeline}) AS matched FROM selected)
            WHERE matches <> matched
        )
        WHERE matches
    """
    return Selection(intervals, params), stays


def _open_items(store: Store, flt: Compiled, now: datetime) -> int:
    selection = select(
        flt, now, window=None, group_by=None, date_field="resolved", where="resolved IS NULL"
    )
    return selection.scalar(store, "SELECT count(*) FROM selected")
