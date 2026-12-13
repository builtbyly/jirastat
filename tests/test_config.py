from datetime import timedelta

import pytest

from jirastat import clock, config
from jirastat.config import ConfigError, Profile


def make_profile(name="team", **overrides):
    values = dict(
        name=name,
        site="https://example.atlassian.net",
        email="you@example.com",
        jql="project = ABC",
    )
    values.update(overrides)
    return Profile(**values)


def test_paths_honor_xdg_dirs(tmp_path):
    assert config.config_path() == tmp_path / "xdg-config" / "jirastat" / "config.toml"
    assert config.store_path("team") == tmp_path / "xdg-data" / "jirastat" / "team.duckdb"


def test_paths_fall_back_to_home(tmp_path, monkeypatch):
    monkeypatch.delenv("XDG_CONFIG_HOME")
    monkeypatch.delenv("XDG_DATA_HOME")
    monkeypatch.setenv("HOME", str(tmp_path))

    assert config.config_path() == tmp_path / ".config" / "jirastat" / "config.toml"
    assert config.store_path("x") == tmp_path / ".local" / "share" / "jirastat" / "x.duckdb"


def test_profile_round_trips_through_toml():
    profile = make_profile(
        changelog_source="per-issue",
        fields={"team": "customfield_NNNNN"},
        stages={"In Review": "active"},
        filters={"clean": "not labels has security-auto"},
    )

    config.save_profile(profile)

    assert config.load_profile("team") == profile


def test_first_saved_profile_becomes_default():
    assert config.save_profile(make_profile("first")) is True
    assert config.save_profile(make_profile("second")) is False

    assert config.load_profile().name == "first"


def test_profile_resolution_prefers_flag_then_env_then_default(monkeypatch):
    for name in ("a", "b", "c"):
        config.save_profile(make_profile(name))

    assert config.load_profile().name == "a"
    monkeypatch.setenv("JIRASTAT_PROFILE", "b")
    assert config.load_profile().name == "b"
    assert config.load_profile("c").name == "c"


def test_unknown_profile_raises():
    config.save_profile(make_profile("team"))

    with pytest.raises(ConfigError):
        config.load_profile("other")


def test_missing_config_raises():
    with pytest.raises(ConfigError):
        config.load_profile()


def test_invalid_stage_override_raises():
    path = config.config_path()
    path.parent.mkdir(parents=True)
    path.write_text(
        'default_profile = "team"\n'
        "[profiles.team]\n"
        'site = "https://example.atlassian.net"\n'
        'email = "you@example.com"\n'
        'jql = "project = ABC"\n'
        "[profiles.team.stages]\n"
        '"In Review" = "reviewing"\n'
    )

    with pytest.raises(ConfigError, match="In Review"):
        config.load_profile()


def test_saving_keeps_other_profiles():
    config.save_profile(make_profile("a"))
    config.save_profile(make_profile("b", jql="project = XYZ"))
    config.save_profile(make_profile("a", jql="project = NEW"))

    assert config.load_profile("a").jql == "project = NEW"
    assert config.load_profile("b").jql == "project = XYZ"


def test_clock_now_is_timezone_aware_utc():
    assert clock.now().utcoffset() == timedelta(0)
