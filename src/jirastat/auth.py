import os

import keyring
from keyring.errors import KeyringError

from jirastat import JirastatError

ENV_VAR = "JIRASTAT_API_TOKEN"
SERVICE = "jirastat"


class AuthError(JirastatError):
    pass


def get_token(email: str) -> str:
    _, token = _lookup(email)
    if not token:
        raise AuthError(
            f"no API token for {email}: set {ENV_VAR} or save one to the keyring with "
            "`jirastat init`"
        )
    return token


def token_source(email: str) -> str | None:
    """Where get_token finds the token, ENV_VAR or "keyring", without the token itself."""
    source, _ = _lookup(email)
    return source


def _lookup(email: str) -> tuple[str | None, str | None]:
    token = os.environ.get(ENV_VAR)
    if token:
        return ENV_VAR, token
    try:
        token = keyring.get_password(SERVICE, email)
    except KeyringError:
        token = None
    return ("keyring", token) if token else (None, None)


def save_token(email: str, token: str) -> None:
    try:
        keyring.set_password(SERVICE, email, token)
    except KeyringError as e:
        raise AuthError(
            f"could not save the token to the keyring ({e}); set {ENV_VAR} instead"
        ) from e
