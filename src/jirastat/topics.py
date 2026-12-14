STAGES = """\
Stages: how jirastat reads your workflow

Every status belongs to one of three stages:

  queue    the issue waits: backlog, triaged, blocked, ready for review
  active   someone works on it: in progress, in review
  done     finished: done, closed, won't do

By default a status takes the stage of its Jira status category:
To Do → queue, In Progress → active, Done → done. Unknown → queue.

Jira's categories often file waiting statuses under In Progress, such as
"Waiting for information" or "Ready for review". That time then counts as
work, so cycle time starts early and flow efficiency looks too good. Override
those statuses in the config, matched by name without regard to case:

  [profiles.<name>.stages]
  "Ready For Review" = "queue"

The next command recomputes everything from the stored history, with no sync.
`jirastat init` prints every status with its default stage.
"""

METRICS = """\
Metrics: what each number measures

Per issue, all in calendar days:

  cycle_time        first entry into active → last entry into done
  lead_time         created → last entry into done
  active_time       time in active stages before the last done
  wait_time         lead_time − active_time, so wait + active = lead
  flow_efficiency   active_time / lead_time
  reopens           transitions from done back to another stage
  back_transitions  transitions from active back to queue
  age               open issues in an active stage: now − first active entry

Rules
  - resolved is the last entry into done, and only for issues that are in a
    done stage now. A reopened issue loses it until it is done again.
  - An issue that reached done without ever entering active has no cycle time.
    `cycle` leaves it out and says how many it left out.
  - Time in done before a reopen counts as wait.
  - Percentiles interpolate linearly, so p85 can fall between two issues.
  - Windowed commands count an issue when it was resolved in the window,
    the last 90 days unless --since/--until say otherwise. --by changes the date.

Forecast
  `forecast` replays history: each simulated week draws the resolved count of
  one past week at random, 10,000 times, with a fixed seed so reruns agree.
  - History is the whole ISO weeks in the window, the last 90 days by default.
    The filters pick both the history and, without --items, the open issues
    to finish. Under 8 weeks of history the forecast is rough.
  - The first lines answer in words. With --deadline the first starts with a
    verdict on the chance of finishing every item by then: On track at 85%
    or more, At risk from 50%, Off track below 50%.
  - confidence 85% with 9 weeks: 85% of the futures finished within 9 weeks.
    With --deadline, by deadline is the items done by then in that share of
    futures, and chance is the share that finished every item.
  - It assumes the team works as it did and no new work joins the items.
    Holidays and scope growth are not modelled; leave room for both.
"""

TOPICS = {"stages": STAGES, "metrics": METRICS}
