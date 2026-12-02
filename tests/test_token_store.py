import pytest

from app.services.token_store import (
    TokenEncryptionError,
    decrypt_credentials,
    encrypt_credentials,
)


def test_credentials_are_encrypted_and_round_trip(app):
    with app.app_context():
        payload = '{"token":"sensitive-value"}'
        encrypted = encrypt_credentials(payload)

        assert payload not in encrypted
        assert decrypt_credentials(encrypted) == payload


def test_missing_encryption_key_fails_closed(app):
    app.config["TOKEN_ENCRYPTION_KEY"] = ""
    with app.app_context(), pytest.raises(TokenEncryptionError):
        encrypt_credentials('{"token":"sensitive-value"}')


def test_invalid_ciphertext_is_rejected(app):
    with app.app_context(), pytest.raises(TokenEncryptionError):
        decrypt_credentials("not-a-fernet-token")

