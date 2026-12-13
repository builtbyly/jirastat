import keyring
import keyring.backend
import pytest
from keyring.errors import KeyringError

from jirastat import auth
from jirastat.auth import AuthError


def test_env_token_wins_over_keyring(monkeypatch, memory_keyring):
    memory_keyring.set_password("jirastat", "you@example.com", "from-keyring")
    monkeypatch.setenv("JIRASTAT_API_TOKEN", "from-env")

    assert auth.get_token("you@example.com") == "from-env"


def test_keyring_token_used_when_env_unset(memory_keyring):
    memory_keyring.set_password("jirastat", "you@example.com", "from-keyring")

    assert auth.get_token("you@example.com") == "from-keyring"


def test_missing_token_raises():
    with pytest.raises(AuthError):
        auth.get_token("you@example.com")


def test_save_token_stores_under_service_and_email(memory_keyring):
    auth.save_token("you@example.com", "secret")

    assert memory_keyring.get_password("jirastat", "you@example.com") == "secret"


class BrokenKeyring(keyring.backend.KeyringBackend):
    priority = 1

    def get_password(self, service, username):
        raise KeyringError("no backend")

    def set_password(self, service, username, password):
        raise KeyringError("no backend")

    def delete_password(self, service, username):
        raise KeyringError("no backend")


def test_unusable_keyring_reads_as_missing_and_fails_to_save_with_advice():
    keyring.set_keyring(BrokenKeyring())

    with pytest.raises(AuthError):
        auth.get_token("you@example.com")
    with pytest.raises(AuthError, match="JIRASTAT_API_TOKEN"):
        auth.save_token("you@example.com", "secret")
