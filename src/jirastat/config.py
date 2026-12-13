import os
import tomllib
from dataclasses import dataclass, field
from pathlib import Path

import tomli_w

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


def _read() -> dict:
    path = config_path()
    if not path.exists():
        return {}
    with path.open("rb") as f:
        return tomllib.load(f)


def load_profile(name: str | None = None) -> Profile:
    data = _read()
    profiles = data.get("profiles", {})
    name = name or os.environ.get("JIRASTAT_PROFILE") or data.get("default_profile")
    if not name:
        raise ConfigError(f"no profile configured in {config_path()}; run `jirastat init`")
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


def save_profile(profile: Profile) -> bool:
    """Write the profile; make it the default when it is the first one. Return whether it was."""
    data = _read()
    profiles = data.setdefault("profiles", {})
    profiles[profile.name] = {
        "site": profile.site,
        "email": profile.email,
        "jql": profile.jql,
        "changelog_source": profile.changelog_source,
        "fields": profile.fields,
        "stages": profile.stages,
        "filters": profile.filters,
    }
    made_default = "default_profile" not in data
    if made_default:
        data["default_profile"] = profile.name
    path = config_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(tomli_w.dumps(data))
    return made_default
