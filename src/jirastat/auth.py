import os

import keyring
from keyring.errors import KeyringError

from jirastat import JirastatError

ENV_VAR = "JIRASTAT_API_TOKEN"
SERVICE = "jirastat"


class AuthError(JirastatError):
    pass


def get_token(email: str) -> str:
    token = os.environ.get(ENV_VAR)
    if token:
        return token
    try:
        token = keyring.get_password(SERVICE, email)
    except KeyringError:
        token = None
    if not token:
        raise AuthError(
            f"no API token for {email}: set {ENV_VAR} or save one to the keyring with "
            "`jirastat init`"
        )
    return token


def save_token(email: str, token: str) -> None:
    try:
        keyring.set_password(SERVICE, email, token)
    except KeyringError as e:
        raise AuthError(
            f"could not save the token to the keyring ({e}); set {ENV_VAR} instead"
        ) from e
