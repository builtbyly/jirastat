from dataclasses import dataclass

from jirastat import JirastatError


class FilterError(JirastatError):
    pass


@dataclass(frozen=True)
class Field:
    name: str
    kind: str
    type: str
    sql: str
    description: str


FIELDS = {
    f.name: f
    for f in [
        Field("type", "stored", "string", '"type"', "Issue type"),
        Field("status", "stored", "string", "status", "Current status"),
        Field("labels", "stored", "multi", "labels", "Labels; match one with `labels has x`"),
        Field("assignee", "stored", "string", "assignee", "Current assignee's display name"),
        Field("epic", "stored", "string", "epic", "Key of the parent epic"),
        Field("created", "stored", "date", "created", "When the issue was created"),
        Field(
            "resolved",
            "stored",
            "date",
            "resolved",
            "Last entry into a done stage; empty unless the issue is done now",
        ),
        Field(
            "cycle_time",
            "derived",
            "duration",
            "cycle_time",
            "First entry into an active stage to the last entry into done",
        ),
        Field(
            "lead_time", "derived", "duration", "lead_time", "Created to the last entry into done"
        ),
        Field("wait_time", "derived", "duration", "wait_time", "lead_time minus active_time"),
        Field(
            "active_time",
            "derived",
            "duration",
            "active_time",
            "Time in active stages before the last entry into done",
        ),
        Field(
            "flow_efficiency",
            "derived",
            "number",
            "flow_efficiency",
            "active_time / lead_time, from 0 to 1",
        ),
        Field(
            "age",
            "derived",
            "duration",
            "age",
            "Open issues in an active stage: now minus the first entry into an active stage",
        ),
        Field("reopens", "derived", "number", "reopens", "Transitions from done to not done"),
        Field(
            "back_transitions",
            "derived",
            "number",
            "back_transitions",
            "Transitions from an active stage back to the queue",
        ),
    ]
}


def lookup(name: str) -> Field:
    if name not in FIELDS:
        raise FilterError(f"unknown field {name!r}; fields: {', '.join(FIELDS)}")
    return FIELDS[name]
