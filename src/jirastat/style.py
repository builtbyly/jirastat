"""jirastat's palette: one style per job, shared by tables, help topics and messages.

Typer styles options in --help as "bold cyan", so everything you type uses the same. Nothing is
colored to mean good or bad. Rich drops the colors in a pipe and under NO_COLOR, so every style
here repeats something the text already says: an "error:" prefix, an n column, a verdict in words.
"""

import os
import re
import sys

from rich.console import Console
from rich.text import Text

TYPED = "bold cyan"  # commands and flags you can type, as Typer shows options
HEADING = "bold"  # titles, headings, verdicts and the terms you scan for
UNTRUSTED = "dim"  # table rows with too few issues to trust their percentiles
ERROR = "bold red"  # the "error:" prefix; the message itself stays plain
WARNING = "yellow"  # the "warning:" prefix

# What gets TYPED: a jirastat command with its words, or a flag on its own.
TYPED_PATTERN = re.compile(r"jirastat(?: [a-z][\w-]*)*|(?<![\w-])--[a-z][\w-]*")
# Shorthand after a help command, as in "jirastat help stages · metrics": each name is typed too.
SHORTHAND_PATTERN = re.compile(r"(?<=· )[\w-]+")


def use_color() -> bool:
    """Style only a terminal, as Rich does: FORCE_COLOR forces it, and NO_COLOR turns it off."""
    if os.environ.get("NO_COLOR"):
        return False
    return bool(os.environ.get("FORCE_COLOR")) or sys.stdout.isatty()


def typed(line: str) -> Text:
    """The line with every command and flag in the typed style."""
    text = Text(line)
    text.highlight_regex(TYPED_PATTERN, TYPED)
    if "jirastat help " in line:
        text.highlight_regex(SHORTHAND_PATTERN, TYPED)
    return text


def warn(message: str) -> None:
    _say("warning:", WARNING, message)


def error(message: str) -> None:
    _say("error:", ERROR, message)


def _say(prefix: str, style: str, message: str) -> None:
    # A new console per message reads FORCE_COLOR and NO_COLOR as they are now.
    console = Console(stderr=True, highlight=False, soft_wrap=True)
    console.print(Text.assemble((prefix, style), " ", message))
