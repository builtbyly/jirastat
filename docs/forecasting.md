# Forecasting With jirastat

`jirastat forecast` answers two planning questions from the team's own history: when is the open work likely done, and what does a deadline allow? This document explains how it works, how to read it, and what it cannot know. For the code, read `src/jirastat/metrics/forecast.py`; for the short version in the terminal, run `jirastat help forecast`.

## How It Works

1. **History.** The forecast takes the whole ISO weeks (Monday to Sunday) in `--since` and `--until`, the last 90 days by default, and counts the issues resolved in each, filtered like the items. Weeks before the synced data are left out, because they would read as weeks with nothing resolved. An `--until` after today is an error: those weeks have not happened, and a deadline goes in `--deadline`.
2. **Futures.** One simulated future draws a past week at random for each coming week and adds up its resolved count until the items are done. 10,000 futures run with a fixed seed, so the same inputs always give the same answer.
3. **Answers.** For 50, 70, 85 and 95%, the table gives the weeks within which that share of futures finished, and the finish date. With `--deadline` it adds how many items that share of futures had done by the deadline, and `all done%`, the share of futures that finished every item.

The items default to the open issues that match the filters; `--items` overrides the count. The start defaults to today; `--start` moves it, for example past the holidays.

## Why Not Divide by the Average?

Dividing the work by the average rate gives roughly the 50% date, which you miss about half the time. A commute that averages 30 minutes makes you late every other day if you leave 30 minutes early; to be on time most days you leave 40 minutes early. The 85% row is that earlier departure: the date to commit to.

The spread between the 50% and 95% rows shows how steady the team is. A narrow spread means steady weeks; a wide one means a few weeks resolve far more than others.

## Reading the Output

```
Forecast (weeks, 23 items, resolved 2026-09-21 → 2026-12-13)
Off track for 2027-03-14: 0.1% chance of all 23 items
By then: 85% sure of at least 10 done
All 23 done: 50% by 2027-05-09, 85% by 2027-05-23

 chance%   weeks   finish       by deadline
    85.0      19   2027-05-23            10

history: 12 weeks from 2026-09-21, 0-4 a week, mean 1.4
```

- **The first lines** give the answer. With a deadline, the verdict is **On track** when `all done%` is 85% or more, **At risk** from 50%, and **Off track** below 50%. It prints in bold, never in a traffic-light color.
- **A row** reads as a sentence: "There is an 85% chance all 23 items are done within 19 weeks, by 2027-05-23, and in those futures at least 10 are done by the deadline." The finish date is the last day of the last week.
- **The deadline** counts its own day and whole weeks only. A note says how many days after the last whole week are left out.
- **The `history:` line** says what the forecast rests on: the number of weeks, the slowest and busiest week, and the mean. Check it before you trust the table. In a 12-week history, one busy week shows up in about one draw in twelve and pulls the fast futures in. Run `jirastat throughput` over the same window to find such a week and decide whether it can happen again.

## Choosing the Chance to Commit To

85% is a common level for a commitment: you miss it about one time in seven. Use 50% only for "the most likely date", never as a promise. Use 95% when a miss is expensive, such as a date another team plans around.

## Choices That Change the Answer

- **Match the history to the work.** The filters pick both the history and the items. A forecast for one epic over the whole team's history assumes the whole team works on that epic. Run it both ways, for example with and without `--assignee`, and treat the two answers as a range.
- **Pick the history window.** Use 8 weeks or more; with fewer, a note says the forecast is rough. Leave out periods that no longer describe the team, such as weeks before someone joined.
- **Start after a known break.** `--start 2027-01-11` begins the future after the holidays, so the holiday weeks do not count against the deadline. The history still ends today.

```
─────── past ────────── today ────────── future ──────▶
--since ······· --until   │   --start ······ --deadline
the weeks it learns from  │   the weeks it plays out
```

## What It Cannot Know

The forecast assumes the coming weeks look like the past ones. It does not know about:

- Work that grows. If 23 items become 30, forecast again with 30. `jirastat growth` shows how much past epics grew after work on them started.
- Issues split or merged differently from before.
- Vacations, holidays inside the forecast, on-call duty or other projects.
- Dependencies on other teams that stall the work.

Re-run the forecast every week or two. The dates should settle as the work progresses; a date that keeps moving out means the work is growing or the pace has dropped.

## See Also

- `jirastat help forecast`: the short version in the terminal.
- `jirastat forecast --help`: every option.
- `jirastat throughput`: the weekly counts the forecast draws from.
- `jirastat growth`: how much each epic grew, to size the room to leave.
- ghstat's `docs/forecasting.md`: the same method over merged pull requests.
