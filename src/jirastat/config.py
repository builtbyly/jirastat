import os
import tomllib
from dataclasses import dataclass, field
from pathlib import Path

import tomlkit
from tomlkit.items import Table

from jirastat import JirastatError

STAGES = ("queue", "active", "done")
CHANGELOG_SOURCES = ("bulk", "per-issue")


class ConfigError(JirastatError):
    pass


@dataclass(frozen=True)
class Profile:
    name: str
    site: str
    email: str
    jql: str
    changelog_source: str = "bulk"
    fields: dict[str, str] = field(default_factory=dict)
    stages: dict[str, str] = field(default_factory=dict)
    filters: dict[str, str] = field(default_factory=dict)


def _base_dir(env_var: str, fallback: str) -> Path:
    value = os.environ.get(env_var)
    return Path(value) if value else Path.home() / fallback


def config_path() -> Path:
    return _base_dir("XDG_CONFIG_HOME", ".config") / "jirastat" / "config.toml"


def store_path(profile_name: str) -> Path:
    return _base_dir("XDG_DATA_HOME", ".local/share") / "jirastat" / f"{profile_name}.duckdb"


def _read(path: Path) -> dict:
    if not path.exists():
        return {}
    with path.open("rb") as f:
        return tomllib.load(f)


def load_profile(name: str | None, path: Path) -> Profile:
    """The named profile in the config file at `path`, or its default_profile."""
    data = _read(path)
    profiles = data.get("profiles", {})
    name = name or data.get("default_profile")
    if not name:
        raise ConfigError(f"no profile configured in {path}; run `jirastat init`")
    if name not in profiles:
        known = ", ".join(sorted(profiles)) or "none"
        raise ConfigError(
            f"unknown profile {name!r} (known: {known}); "
            f"run `jirastat init --profile {name}` to create it"
        )
    return _parse_profile(name, profiles[name])


def _parse_profile(name: str, raw: dict) -> Profile:
    missing = [key for key in ("site", "email", "jql") if not raw.get(key)]
    if missing:
        raise ConfigError(
            f"profile {name!r} is missing {', '.join(missing)}; "
            f"run `jirastat init --profile {name}`"
        )
    stages = dict(raw.get("stages", {}))
    for status, stage in stages.items():
        if stage not in STAGES:
            raise ConfigError(
                f"profile {name!r}: stage {stage!r} for status {status!r} "
                f"must be one of {', '.join(STAGES)}"
            )
    source = raw.get("changelog_source", "bulk")
    if source not in CHANGELOG_SOURCES:
        raise ConfigError(
            f"profile {name!r}: changelog_source must be one of {', '.join(CHANGELOG_SOURCES)}"
        )
    return Profile(
        name=name,
        site=raw["site"].rstrip("/"),
        email=raw["email"],
        jql=raw["jql"],
        changelog_source=source,
        fields=dict(raw.get("fields", {})),
        stages=stages,
        filters=dict(raw.get("filters", {})),
    )


HEADER = (
    "jirastat configuration. Edit freely: jirastat keeps your comments.",
    "Explain the terms: jirastat help stages · metrics · forecast",
)
SECTIONS = ("fields", "stages", "filters")
SECTION_COMMENTS = {
    "fields": "custom field IDs that jirastat init found",
    "stages": "queue, active or done; default: the Jira status category",
    "filters": "named filters: use with --filter NAME",
}
SECTION_EXAMPLES = {
    "stages": ('"In Review" = "queue"', "see: jirastat help stages"),
    "filters": ("bugs = 'type = Bug'", "see: jirastat fields, for what to filter on"),
}


def save_profile(profile: Profile, path: Path) -> bool:
    """Write the profile to the config file at `path`; make it the default when it is the
    first one. Return whether it was. Edits the file in place, so comments, the user's and
    jirastat's own, survive."""
    doc = tomlkit.parse(path.read_text()) if path.exists() else _new_document()
    made_default = "default_profile" not in doc
    if made_default:
        doc["default_profile"] = profile.name
        doc["default_profile"].comment("used without --profile or JIRASTAT_PROFILE")
    if "profiles" not in doc:
        doc.add(tomlkit.nl())
        doc.add(tomlkit.comment("One profile per Jira scope: pick one with --profile NAME."))
        doc.add("profiles", tomlkit.table(is_super_table=True))
    profiles = doc["profiles"]
    if profile.name in profiles:
        _update_profile(profiles[profile.name], profile)
    else:
        profiles[profile.name] = _new_profile(profile)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(tomlkit.dumps(doc))
    return made_default


def _new_document() -> tomlkit.TOMLDocument:
    doc = tomlkit.document()
    for line in HEADER:
        doc.add(tomlkit.comment(line))
    doc.add(tomlkit.nl())
    return doc


def _scalars(profile: Profile) -> dict[str, str]:
    return {
        "site": profile.site,
        "email": profile.email,
        "jql": profile.jql,
        "changelog_source": profile.changelog_source,
    }


def _new_profile(profile: Profile) -> Table:
    table = tomlkit.table()
    for key, value in _scalars(profile).items():
        table[key] = value
    table["email"].comment("the token lives in the keychain or JIRASTAT_API_TOKEN")
    table["jql"].comment("what sync fetches; a changed JQL fetches everything again")
    table["changelog_source"].comment("bulk, or per-issue when bulk is refused")
    for name in SECTIONS:
        section = tomlkit.table()
        section.comment(SECTION_COMMENTS[name])
        for key, value in getattr(profile, name).items():
            section[key] = value
        for line in SECTION_EXAMPLES.get(name, ()):
            section.add(tomlkit.comment(line))
        table[name] = section
    return table


def _update_profile(table: Table, profile: Profile) -> None:
    """Change only what differs, so comments on untouched lines stay put."""
    for key, value in _scalars(profile).items():
        if table.get(key) != value:
            table[key] = value
    for name in SECTIONS:
        wanted = getattr(profile, name)
        if name not in table:
            table[name] = tomlkit.table()
        section = table[name]
        for key in [k for k in section if k not in wanted]:
            del section[key]
        for key, value in wanted.items():
            if section.get(key) != value:
                section[key] = value
