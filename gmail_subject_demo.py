"""Standalone local Google OAuth demo that lists five recent Gmail subjects.

This app is independent of MailMind's Flask application and database. It keeps
OAuth credentials in process memory and is intended only for local testing.
"""

from __future__ import annotations

import json
import os
import secrets
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from dotenv import load_dotenv
from flask import Flask, flash, redirect, render_template, request, session, url_for
from google.auth.exceptions import GoogleAuthError
from google.auth.transport.requests import AuthorizedSession
from google.oauth2.credentials import Credentials
from google_auth_oauthlib.flow import Flow
from oauthlib.oauth2.rfc6749.errors import InsecureTransportError
from requests.exceptions import RequestException
from werkzeug.serving import WSGIRequestHandler


ROOT = Path(__file__).resolve().parent
load_dotenv(ROOT / ".env", override=True)

GOOGLE_SCOPES = [
    "openid",
    "https://www.googleapis.com/auth/userinfo.email",
    "https://www.googleapis.com/auth/gmail.readonly",
]
GMAIL_READONLY_SCOPE = "https://www.googleapis.com/auth/gmail.readonly"
CALLBACK_URI = (
    os.getenv("GOOGLE_DEMO_REDIRECT_URI")
    or os.getenv("GOOGLE_REDIRECT_URI")
    or "http://127.0.0.1:5000/auth/google/callback"
)
DEMO_PORT = urlparse(CALLBACK_URI).port or 5000
TEMPLATE_DIR = ROOT / "gmail_demo_templates"

_callback = urlparse(CALLBACK_URI)
if _callback.scheme == "http" and _callback.hostname in {"127.0.0.1", "localhost", "::1"}:
    # OAuthLib blocks HTTP except for loopback development. This app only
    # accepts loopback callback URLs and binds its server to 127.0.0.1.
    os.environ["OAUTHLIB_INSECURE_TRANSPORT"] = "1"
else:
    os.environ.pop("OAUTHLIB_INSECURE_TRANSPORT", None)

app = Flask(__name__, template_folder=str(TEMPLATE_DIR))
app.secret_key = os.getenv("SECRET_KEY") or secrets.token_urlsafe(48)
app.config.update(
    SESSION_COOKIE_HTTPONLY=True,
    SESSION_COOKIE_SAMESITE="Lax",
    SESSION_COOKIE_SECURE=False,  # This demo only binds to loopback HTTP.
)

# OAuth state and credentials stay server-side; the signed browser cookie only
# contains random lookup IDs. Restarting this demo clears its in-memory logins.
pending_flows: dict[str, tuple[Flow, str]] = {}
credentials_by_session: dict[str, Credentials] = {}


class GmailDemoApiError(RuntimeError):
    """A safe, user-facing Gmail REST API error."""


class DemoRequestHandler(WSGIRequestHandler):
    """Keep one-time OAuth callback codes and state out of terminal logs."""

    def log_request(self, code="-", size="-"):
        original_path = self.path
        try:
            parsed = urlparse(original_path)
            if parsed.path == _callback.path:
                self.path = parsed.path
            super().log_request(code, size)
        finally:
            self.path = original_path


def _google_client_config() -> dict[str, Any]:
    inline_config = os.getenv("GOOGLE_CLIENT_CONFIG_JSON", "").strip()
    if inline_config:
        try:
            value = json.loads(inline_config)
        except json.JSONDecodeError as exc:
            raise ValueError("GOOGLE_CLIENT_CONFIG_JSON is not valid JSON.") from exc
        if not isinstance(value, dict):
            raise ValueError("GOOGLE_CLIENT_CONFIG_JSON must contain a JSON object.")
        return value

    configured_path = Path(os.getenv("GOOGLE_CLIENT_SECRETS_FILE", "credentials.json"))
    if not configured_path.is_absolute():
        configured_path = ROOT / configured_path
    try:
        with configured_path.open(encoding="utf-8") as file:
            value = json.load(file)
    except OSError as exc:
        raise ValueError(
            "Google OAuth credentials were not found. Check GOOGLE_CLIENT_SECRETS_FILE in .env."
        ) from exc
    if not isinstance(value, dict):
        raise ValueError("The Google OAuth credentials file must contain a JSON object.")
    return value


def _oauth_flow(*, state: str | None = None, verifier: str | None = None) -> Flow:
    callback = urlparse(CALLBACK_URI)
    if callback.scheme != "http" or callback.hostname not in {"127.0.0.1", "localhost"}:
        raise ValueError("The demo callback must use local HTTP at 127.0.0.1 or localhost.")
    flow = Flow.from_client_config(
        _google_client_config(),
        scopes=GOOGLE_SCOPES,
        state=state,
        code_verifier=verifier,
        autogenerate_code_verifier=True,
    )
    flow.redirect_uri = CALLBACK_URI
    return flow


def _recent_subjects(credentials: Credentials) -> list[str]:
    if not credentials.has_scopes([GMAIL_READONLY_SCOPE]):
        raise PermissionError("Google did not grant MailMind's Gmail read-only permission.")

    base_url = "https://gmail.googleapis.com/gmail/v1/users/me/messages"
    rows: list[tuple[int, str]] = []
    with AuthorizedSession(credentials) as http:
        listing = http.get(
            base_url,
            params={"labelIds": "INBOX", "maxResults": 5},
            timeout=20,
        )
        if listing.status_code == 403:
            raise GmailDemoApiError(
                "Google denied Gmail access. Confirm the Gmail API is enabled and approve Gmail read-only access."
            )
        if listing.status_code == 401:
            raise GmailDemoApiError("Google sign-in expired. Sign in again to continue.")
        listing.raise_for_status()

        for item in listing.json().get("messages", []):
            response = http.get(
                f"{base_url}/{item['id']}",
                params={"format": "metadata", "metadataHeaders": "Subject"},
                timeout=20,
            )
            if response.status_code == 403:
                raise GmailDemoApiError(
                    "Google denied Gmail access. Confirm the Gmail API is enabled and approve Gmail read-only access."
                )
            if response.status_code == 401:
                raise GmailDemoApiError("Google sign-in expired. Sign in again to continue.")
            response.raise_for_status()
            message = response.json()
            subject = next(
                (
                    header.get("value", "").strip()
                    for header in message.get("payload", {}).get("headers", [])
                    if header.get("name", "").casefold() == "subject"
                ),
                "(No subject)",
            ) or "(No subject)"
            rows.append((int(message.get("internalDate", 0)), subject))
    rows.sort(key=lambda row: row[0], reverse=True)
    return [subject for _, subject in rows]


@app.get("/")
def index():
    subjects: list[str] = []
    error = None
    demo_id = session.get("demo_id")
    credentials = credentials_by_session.get(demo_id or "")
    if credentials:
        try:
            subjects = _recent_subjects(credentials)
        except PermissionError as exc:
            credentials_by_session.pop(demo_id or "", None)
            error = str(exc)
        except GmailDemoApiError as exc:
            error = str(exc)
        except (GoogleAuthError, RequestException, OSError, ValueError) as exc:
            app.logger.warning("Gmail demo could not load subjects: %s", type(exc).__name__)
            error = "Could not load Gmail subjects. Check the granted permission and try signing in again."
    return render_template(
        "subjects.html",
        subjects=subjects,
        connected=credentials is not None and error is None,
        error=error,
    )


@app.get("/login")
def login():
    try:
        flow = _oauth_flow()
        authorization_url, state = flow.authorization_url(
            access_type="offline",
            include_granted_scopes="true",
            prompt="consent",
        )
    except (OSError, ValueError) as exc:
        flash(str(exc), "error")
        return redirect(url_for("index"))

    flow_id = secrets.token_urlsafe(32)
    pending_flows[flow_id] = (flow, state)
    session["pending_flow_id"] = flow_id
    session.setdefault("demo_id", secrets.token_urlsafe(32))
    return redirect(authorization_url)


@app.get("/auth/google/callback")
def oauth2callback():
    flow_id = session.pop("pending_flow_id", None)
    pending = pending_flows.pop(flow_id or "", None)
    if not pending:
        flash("Sign-in expired. Start again with the button below.", "error")
        return redirect(url_for("index"))

    flow, expected_state = pending
    if request.args.get("error"):
        flash("Google sign-in was cancelled.", "error")
        return redirect(url_for("index"))
    if not session.get("demo_id") or session.get("demo_id") is None:
        flash("Your browser session expired. Start sign-in again.", "error")
        return redirect(url_for("index"))
    if request.args.get("state") != expected_state:
        flash("Google sign-in could not be verified. Start again.", "error")
        return redirect(url_for("index"))

    try:
        flow.fetch_token(authorization_response=request.url)
        credentials = flow.credentials
    except Warning as exc:
        if "scope has changed" in str(exc).casefold():
            flash(
                "Google did not grant Gmail read-only access. Approve the Gmail permission on Google's consent screen.",
                "error",
            )
            return redirect(url_for("index"))
        app.logger.warning("Gmail demo OAuth exchange warning: %s", type(exc).__name__)
        flash("Google sign-in did not complete. Try again.", "error")
        return redirect(url_for("index"))
    except InsecureTransportError:
        app.logger.warning("OAuthLib rejected a non-loopback or unconfigured insecure callback.")
        flash("OAuth requires the configured local callback. Check the callback URL and restart the demo.", "error")
        return redirect(url_for("index"))
    except (GoogleAuthError, OSError, ValueError) as exc:
        app.logger.warning("Gmail demo OAuth exchange failed: %s", type(exc).__name__)
        flash("Google sign-in failed. Check the callback URL and try again.", "error")
        return redirect(url_for("index"))

    demo_id = session["demo_id"]
    credentials_by_session[demo_id] = credentials
    return redirect(url_for("index"))


@app.get("/logout")
def logout():
    credentials_by_session.pop(session.get("demo_id", ""), None)
    session.clear()
    return redirect(url_for("index"))


if __name__ == "__main__":
    try:
        _google_client_config()
    except ValueError as exc:
        raise SystemExit(str(exc)) from exc
    app.run(
        host="127.0.0.1",
        port=DEMO_PORT,
        debug=False,
        request_handler=DemoRequestHandler,
    )
