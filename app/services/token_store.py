"""Encrypt and decrypt Google OAuth credentials at rest."""

from cryptography.fernet import Fernet, InvalidToken
from flask import current_app


class TokenEncryptionError(RuntimeError):
    """Raised when credentials cannot safely be read or written."""


def _fernet() -> Fernet:
    key = current_app.config.get("TOKEN_ENCRYPTION_KEY", "")
    if not key:
        raise TokenEncryptionError(
            "TOKEN_ENCRYPTION_KEY is missing; configure it before connecting Gmail."
        )
    try:
        return Fernet(key.encode("ascii"))
    except (ValueError, UnicodeEncodeError) as exc:
        raise TokenEncryptionError("TOKEN_ENCRYPTION_KEY is not a valid Fernet key.") from exc


def encrypt_value(value: str) -> str:
    """Encrypt a short-lived or persistent secret before storing it."""
    return _fernet().encrypt(value.encode("utf-8")).decode("ascii")


def decrypt_value(encrypted_value: str) -> str:
    try:
        return _fernet().decrypt(encrypted_value.encode("ascii")).decode("utf-8")
    except (InvalidToken, UnicodeEncodeError, UnicodeDecodeError) as exc:
        raise TokenEncryptionError("Stored encrypted value could not be decrypted.") from exc


def encrypt_credentials(serialized_credentials: str) -> str:
    return encrypt_value(serialized_credentials)


def decrypt_credentials(encrypted_credentials: str) -> str:
    return decrypt_value(encrypted_credentials)

