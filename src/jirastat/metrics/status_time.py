from jirastat.clock import Clock
from jirastat.filters.compile import Compiled
from jirastat.filters.options import Window
from jirastat.metrics import Result
from jirastat.store import Store


def run(store: Store, flt: Compiled, window: Window, group_by: str | None, clock: Clock) -> Result:
    raise NotImplementedError
