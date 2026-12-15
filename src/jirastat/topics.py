"""The glossary behind `jirastat help TOPIC`, in Rich markup: [bold] for headings and terms,
\\[ for a literal [.

Every line fits a 60-column terminal (tests check it), because the terminal rewraps longer
lines and breaks the indentation.
"""

from jirastat.style import TYPED, TYPED_PATTERN

STAGES = """\
[bold]Stages[/bold]: how jirastat reads your workflow

Every status belongs to one of three stages:

  [bold]queue[/bold]    the issue waits
           backlog, triaged, blocked, ready for review

  [bold]active[/bold]   someone works on it
           in progress, in review

  [bold]done[/bold]     finished
           done, closed, won't do

By default a status takes the stage of its Jira status
category: To Do → queue, In Progress → active,
Done → done, anything else → queue.

[bold]Good to know[/bold]

  • Jira often files waiting statuses under In Progress,
    such as "Waiting for information". That time then
    counts as work: cycle time starts early and flow
    efficiency looks too good.
  • Override such a status in the config, matched by
    name without regard to case:

      \\[profiles.NAME.stages]
      "Ready For Review" = "queue"

  • The next command recomputes everything from the
    stored history, with no sync.
  • Every status with its stage: jirastat init.

[bold]See also[/bold]

  jirastat help metrics    what each number measures
"""

METRICS = """\
[bold]Metrics[/bold]: what each number measures

Per issue, all in calendar days:

  [bold]cycle_time[/bold]         first active → last done
  [bold]lead_time[/bold]          created → last done
  [bold]active_time[/bold]        time in active stages
                     before the last done
  [bold]wait_time[/bold]          lead_time − active_time
  [bold]flow_efficiency[/bold]    active_time / lead_time
  [bold]reopens[/bold]            done → another stage
  [bold]back_transitions[/bold]   active → queue
  [bold]age[/bold]                open and active: now −
                     first active entry

Statistics: [bold]n[/bold] counts the issues, [bold]pXX[/bold] is the time XX% of
them took at most. p50 is normal flow, p85 is what to
commit to, p95 finds outliers.

Per epic, growth counts from work start, when one of its
issues is first active in it, or from --since:

  [bold]at start[/bold]   its issues at that moment
  [bold]added[/bold]      joins since, moves in included
  [bold]removed[/bold]    leaves since, moves out included
  [bold]growth[/bold]     (added − removed) / at start

[bold]Good to know[/bold]

  • resolved is the last entry into done, and only for
    issues that are done now. A reopened issue loses it
    until it is done again.
  • An issue that reached done without ever being
    active has no cycle time; cycle-time says how many
    it left out.
  • Time in done before a reopen counts as wait.
  • Percentiles interpolate, so p85 can fall between
    two issues.
  • Windowed commands count an issue resolved in the
    window: the last 90 days unless --since or --until
    say otherwise. --by changes the date.
  • growth sees synced issues only: a move to an epic
    outside them counts as removed, and an issue that
    left the JQL leaves no trace.

[bold]See also[/bold]

  jirastat help stages     queue, active and done
  jirastat help forecast   how forecast reads history
"""

FORECAST = """\
[bold]Forecast[/bold]: when the work is likely done

  jirastat forecast --items 23 --deadline 2027-03-21

The forecast replays history: each simulated week draws
the issues resolved in one past week, at random. 10,000
futures run with a fixed seed, so reruns agree.

  [bold]chance%[/bold]       share of the futures done within the
                weeks shown: 85% with 9 weeks means 85
                of 100 futures were done within 9 weeks
  [bold]by deadline[/bold]   items done by the deadline in that
                share of futures
  [bold]all done%[/bold]     futures that finish every item by
                the deadline
  [bold]finishes%[/bold]     with --growth, futures that finish
                within 10 years
  [bold]year pace[/bold]     with --growth, done a week to finish
                in about a year, from the means:
                joined/week + items / 52

The first lines answer in words. With --deadline the
verdict follows all done%: [bold]On track[/bold] at 85% or more,
[bold]At risk[/bold] from 50% and [bold]Off track[/bold] below 50%. When
most futures never finish, the dates give way to the
paces and the year pace, and the tables are left out.

[bold]Good to know[/bold]

  • History is the whole weeks in --since and --until,
    the last 90 days by default, never before the
    synced data. Under 8 weeks it is rough. The
    history: note gives its slowest and busiest week.
  • An --until after today is an error: those weeks
    have not happened. A deadline goes in --deadline.
  • The filters pick both the history and, without
    --items, the open issues to finish.
  • It assumes the team keeps its pace. Leave room for
    holidays.
  • Without --growth it assumes no new work joins. With
    it, each week also replays what joined that past
    week: issues created, or with --epic, joined minus
    left. With a status filter, an issue joins when its
    status starts to match, leaves when it stops. An
    epic's breakdown reads as growth; --since skips it.

[bold]See also[/bold]

  jirastat help metrics    n, pXX and the per-issue times
  jirastat growth          how much each epic grew
"""

TOPICS = {"stages": STAGES, "metrics": METRICS, "forecast": FORECAST}


def styled(topic: str) -> str:
    """The topic with every command and flag in the typed style."""
    return TYPED_PATTERN.sub(lambda match: f"[{TYPED}]{match.group()}[/]", TOPICS[topic])
