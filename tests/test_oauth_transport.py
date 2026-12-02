import os

from flask import Flask
from oauthlib.oauth2.rfc6749.utils import is_secure_transport

from app import _configure_oauthlib_transport
from app.request_logging import redact_oauth_callback_path


def test_local_debug_callback_allows_loopback_http(monkeypatch):
    app = Flask("local-oauth-test")
    app.config.update(
        DEBUG=True,
        GOOGLE_REDIRECT_URI="http://127.0.0.1:5000/auth/google/callback",
    )
    monkeypatch.delenv("OAUTHLIB_INSECURE_TRANSPORT", raising=False)

    _configure_oauthlib_transport(app)

    assert os.environ["OAUTHLIB_INSECURE_TRANSPORT"] == "1"
    assert is_secure_transport("http://127.0.0.1:5000/auth/google/callback?code=one-time")


def test_production_callback_keeps_oauthlib_https_check(monkeypatch):
    app = Flask("production-oauth-test")
    app.config.update(
        DEBUG=False,
        GOOGLE_REDIRECT_URI="https://mailmind.example/auth/google/callback",
    )
    monkeypatch.setenv("OAUTHLIB_INSECURE_TRANSPORT", "1")

    _configure_oauthlib_transport(app)

    assert "OAUTHLIB_INSECURE_TRANSPORT" not in os.environ
    assert not is_secure_transport("http://mailmind.example/auth/google/callback")


def test_callback_query_is_removed_from_access_logs():
    path = "/auth/google/callback?state=secret-state&code=one-time-code&scope=email"

    assert redact_oauth_callback_path(path) == "/auth/google/callback"
    assert redact_oauth_callback_path("/auth/google") == "/auth/google"

