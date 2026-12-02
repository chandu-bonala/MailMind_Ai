"""Google OAuth flow and credential refresh helpers."""

import json
from pathlib import Path
from typing import Any

from flask import current_app, session, url_for
from google.auth.transport.requests import Request
from google.oauth2.credentials import Credentials
from google_auth_oauthlib.flow import Flow

from ..extensions import db
from ..models import GoogleAccount, utc_now
from .token_store import decrypt_credentials, encrypt_credentials

GOOGLE_SCOPES = [
    "openid",
    "https://www.googleapis.com/auth/userinfo.email",
    "https://www.googleapis.com/auth/gmail.readonly",
]


class ReauthorizationRequired(RuntimeError):
    """Raised when saved credentials cannot access Gmail anymore."""


def _load_google_client_config() -> dict[str, Any]:
    """Load OAuth client details from deployment env or the local JSON file."""
    configured_json = current_app.config.get("GOOGLE_CLIENT_CONFIG_JSON", "")
    if configured_json:
        try:
            client_data = json.loads(configured_json)
        except (TypeError, json.JSONDecodeError) as exc:
            raise ValueError("GOOGLE_CLIENT_CONFIG_JSON must contain valid OAuth client JSON.") from exc
        if not isinstance(client_data, dict):
            raise ValueError("GOOGLE_CLIENT_CONFIG_JSON must contain a JSON object.")
        return client_data

    path = Path(current_app.config["GOOGLE_CLIENT_SECRETS_FILE"])
    with path.open(encoding="utf-8") as file:
        return json.load(file)


def create_oauth_flow(
    state: str | None = None, code_verifier: str | None = None
) -> Flow:
    flow = Flow.from_client_config(
        _load_google_client_config(),
        scopes=GOOGLE_SCOPES,
        state=state,
        code_verifier=code_verifier,
        autogenerate_code_verifier=True,
    )
    flow.redirect_uri = current_app.config["GOOGLE_REDIRECT_URI"] or url_for(
        "auth.google_callback", _external=True
    )
    return flow


def google_client_id() -> str:
    client_data = _load_google_client_config()
    client = client_data.get("web") or client_data.get("installed") or {}
    client_id = client.get("client_id")
    if not client_id:
        raise ValueError("Google OAuth client file does not include a client_id.")
    return str(client_id)


def save_account(google_sub: str, email: str, credentials: Any) -> GoogleAccount:
    account = db.session.get(GoogleAccount, google_sub)
    if account is None:
        account = GoogleAccount(google_sub=google_sub, email=email)
        db.session.add(account)
    account.email = email
    account.encrypted_credentials = encrypt_credentials(credentials.to_json())
    db.session.commit()
    session.clear()
    session["account_sub"] = google_sub
    return account


def load_credentials(account: GoogleAccount) -> Credentials:
    try:
        credentials = Credentials.from_authorized_user_info(
            json.loads(decrypt_credentials(account.encrypted_credentials)), scopes=GOOGLE_SCOPES
        )
        if credentials.expired:
            if not credentials.refresh_token:
                raise ReauthorizationRequired("Google did not provide a refresh token.")
            credentials.refresh(Request())
            account.encrypted_credentials = encrypt_credentials(credentials.to_json())
            account.connected_at = account.connected_at or utc_now()
            db.session.commit()
        if not credentials.valid:
            raise ReauthorizationRequired("Google credentials are no longer valid.")
        return credentials
    except ReauthorizationRequired:
        raise
    except Exception as exc:
        raise ReauthorizationRequired("Google credentials need to be renewed.") from exc

