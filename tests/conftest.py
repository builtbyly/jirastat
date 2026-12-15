import keyring
import keyring.backend
import pytest


class MemoryKeyring(keyring.backend.KeyringBackend):
    priority = 1

    def __init__(self):
        super().__init__()
        self.passwords: dict[tuple[str, str], str] = {}

    def get_password(self, service, username):
        return self.passwords.get((service, username))

    def set_password(self, service, username, password):
        self.passwords[(service, username)] = password

    def delete_password(self, service, username):
        self.passwords.pop((service, username), None)


@pytest.fixture(autouse=True)
def isolated_env(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "xdg-config"))
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "xdg-data"))
    for name in ("JIRASTAT_PROFILE", "JIRASTAT_API_TOKEN", "JIRASTAT_CONFIG", "JIRASTAT_DB"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("COLUMNS", "200")


@pytest.fixture(autouse=True)
def memory_keyring():
    previous = keyring.get_keyring()
    backend = MemoryKeyring()
    keyring.set_keyring(backend)
    yield backend
    keyring.set_keyring(previous)


@pytest.fixture
def golden_env(monkeypatch):
    """A `team` profile whose store holds the golden dataset, with the clock frozen."""
    from jirastat import clock, config

    from fixtures import GOLDEN_NOW, build_store, golden_profile

    config.save_profile(golden_profile(), config.config_path())
    build_store(config.store_path("team")).close()
    monkeypatch.setattr(clock, "now", lambda: GOLDEN_NOW)


@pytest.fixture
def cli():
    from typer.testing import CliRunner

    from jirastat.cli import app

    runner = CliRunner()

    def invoke(*args, env=None, input=None):
        return runner.invoke(app, list(args), env=env, input=input)

    return invoke
