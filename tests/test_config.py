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

    config.save_profile(profile, config.config_path())

    assert config.load_profile("team", config.config_path()) == profile


def test_first_saved_profile_becomes_default():
    assert config.save_profile(make_profile("first"), config.config_path()) is True
    assert config.save_profile(make_profile("second"), config.config_path()) is False

    assert config.load_profile(None, config.config_path()).name == "first"


def test_profile_resolution_prefers_the_name_then_the_default():
    for name in ("a", "b"):
        config.save_profile(make_profile(name), config.config_path())

    assert config.load_profile(None, config.config_path()).name == "a"
    assert config.load_profile("b", config.config_path()).name == "b"


def test_unknown_profile_raises():
    config.save_profile(make_profile("team"), config.config_path())

    with pytest.raises(ConfigError):
        config.load_profile("other", config.config_path())


def test_missing_config_raises():
    with pytest.raises(ConfigError):
        config.load_profile(None, config.config_path())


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
        config.load_profile(None, config.config_path())


def test_saving_keeps_other_profiles():
    config.save_profile(make_profile("a"), config.config_path())
    config.save_profile(make_profile("b", jql="project = XYZ"), config.config_path())
    config.save_profile(make_profile("a", jql="project = NEW"), config.config_path())

    assert config.load_profile("a", config.config_path()).jql == "project = NEW"
    assert config.load_profile("b", config.config_path()).jql == "project = XYZ"


def test_clock_now_is_timezone_aware_utc():
    assert clock.now().utcoffset() == timedelta(0)


def test_a_new_config_explains_itself():
    config.save_profile(make_profile(), config.config_path())
    text = config.config_path().read_text()

    assert "# used without --profile or JIRASTAT_PROFILE" in text
    assert "# One profile per Jira scope: pick one with --profile NAME." in text
    assert "# what sync fetches; a changed JQL fetches everything again" in text
    assert "# queue, active or done; default: the Jira status category" in text
    assert '# "In Review" = "queue"' in text
    assert "# named filters: use with --filter NAME" in text
    assert "# bugs = 'type = Bug'" in text


def test_saving_keeps_the_users_comments_and_edits():
    config.save_profile(make_profile(stages={"Blocked": "queue"}), config.config_path())
    path = config.config_path()
    path.write_text(
        path.read_text().replace('Blocked = "queue"', 'Blocked = "queue"  # waits on another team')
        + "\n# my note at the end\n"
    )

    config.save_profile(
        make_profile(jql="project = NEW", stages={"Blocked": "queue"}), config.config_path()
    )
    text = path.read_text()

    assert 'Blocked = "queue"  # waits on another team' in text
    assert "# my note at the end" in text
    assert "# what sync fetches" in text
    assert config.load_profile("team", config.config_path()).jql == "project = NEW"


def test_saving_removes_keys_the_profile_no_longer_has():
    config.save_profile(make_profile(fields={"team": "customfield_NNNNN"}), config.config_path())
    config.save_profile(make_profile(fields={}), config.config_path())

    assert config.load_profile("team", config.config_path()).fields == {}
