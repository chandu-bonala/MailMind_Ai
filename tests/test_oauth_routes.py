from urllib.parse import urlparse
from types import SimpleNamespace

from app.extensions import db
from app.models import GoogleAccount
from app.services.token_store import decrypt_value, encrypt_value


class FakeFlow:
    def __init__(self, state=None):
        self.state = state
        self.code_verifier = "test-pkce-verifier"

    def authorization_url(self, **kwargs):
        assert kwargs["access_type"] == "offline"
        return "https://accounts.google.test/oauth", "test-state"


def test_oauth_start_saves_state_in_session(client, monkeypatch):
    monkeypatch.setattr("app.blueprints.auth.routes.create_oauth_flow", FakeFlow)

    response = client.get("/auth/google")

    assert response.status_code == 302
    assert urlparse(response.location).netloc == "accounts.google.test"
    with client.session_transaction() as session:
        assert session["oauth_state"] == "test-state"
        encrypted_verifier = session["oauth_code_verifier"]
    assert encrypted_verifier != "test-pkce-verifier"
    assert decrypt_value(encrypted_verifier) == "test-pkce-verifier"


def test_oauth_callback_rejects_state_mismatch(client):
    with client.session_transaction() as session:
        session["oauth_state"] = "expected-state"

    response = client.get("/auth/google/callback?state=attacker-state&code=unused")

    assert response.status_code == 302
    assert response.location.endswith("/")
    assert db.session.execute(db.select(GoogleAccount)).all() == []


def test_denied_google_consent_returns_to_dashboard(client):
    with client.session_transaction() as session:
        session["oauth_state"] = "test-state"

    response = client.get("/auth/google/callback?error=access_denied&state=test-state")

    assert response.status_code == 302
    assert response.location.endswith("/")


def test_oauth_callback_persists_verified_account(client, monkeypatch):
    class CallbackFlow:
        def __init__(self, code_verifier):
            self.code_verifier = code_verifier

        credentials = SimpleNamespace(
            id_token="verified-id-token",
            to_json=lambda: '{"token":"access-token","refresh_token":"refresh-token"}',
        )

        def fetch_token(self, authorization_response):
            assert "code=valid-code" in authorization_response
            assert self.code_verifier == "persisted-pkce-verifier"

    monkeypatch.setattr(
        "app.blueprints.auth.routes.create_oauth_flow",
        lambda state, code_verifier: CallbackFlow(code_verifier),
    )
    monkeypatch.setattr(
        "app.blueprints.auth.routes.id_token.verify_oauth2_token",
        lambda token, request, client_id, **kwargs: {
            "sub": "google-sub-123",
            "email": "person@example.com",
            "email_verified": True,
        },
    )
    monkeypatch.setattr("app.blueprints.auth.routes.google_client_id", lambda: "test-client-id")
    with client.session_transaction() as session:
        session["oauth_state"] = "test-state"
        session["oauth_code_verifier"] = encrypt_value("persisted-pkce-verifier")

    response = client.get(
        "/auth/google/callback?state=test-state&code=valid-code", follow_redirects=False
    )

    assert response.status_code == 302
    account = db.session.get(GoogleAccount, "google-sub-123")
    assert account is not None
    assert account.email == "person@example.com"


def test_disconnect_removes_saved_credentials(client, app):
    with app.app_context():
        account = GoogleAccount(
            google_sub="google-sub-456",
            email="person@example.com",
            encrypted_credentials="encrypted-test-value",
        )
        db.session.add(account)
        db.session.commit()
    with client.session_transaction() as session:
        session["account_sub"] = "google-sub-456"

    response = client.post("/auth/disconnect")

    assert response.status_code == 302
    assert db.session.get(GoogleAccount, "google-sub-456") is None

