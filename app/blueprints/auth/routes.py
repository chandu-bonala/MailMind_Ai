from flask import current_app, flash, redirect, request, session, url_for
from google.auth.transport.requests import Request as GoogleRequest
from google.oauth2 import id_token
from oauthlib.oauth2.rfc6749.errors import InsecureTransportError
from requests import RequestException

from ...extensions import db
from ...models import GoogleAccount
from ...services.google_oauth import (
    ReauthorizationRequired,
    create_oauth_flow,
    google_client_id,
    load_credentials,
    save_account,
)
from ...services.token_store import TokenEncryptionError, decrypt_value, encrypt_value
from . import auth_bp


class GmailScopeNotGranted(RuntimeError):
    """Google completed sign-in without granting MailMind its Gmail scope."""


def current_account() -> GoogleAccount | None:
    account_sub = session.get("account_sub")
    if not account_sub:
        return None
    return db.session.get(GoogleAccount, account_sub)


@auth_bp.get("/google")
def google_login():
    try:
        flow = create_oauth_flow()
        authorization_url, state = flow.authorization_url(
            access_type="offline",
            include_granted_scopes="true",
            prompt="consent",
        )
        if not flow.code_verifier:
            raise ValueError("OAuth PKCE verifier was not generated.")
        session["oauth_state"] = state
        session["oauth_code_verifier"] = encrypt_value(flow.code_verifier)
        return redirect(authorization_url)
    except (OSError, ValueError, TokenEncryptionError) as exc:
        current_app.logger.warning("Gmail OAuth could not start: %s", exc)
        flash("Gmail connection is not configured yet. Follow the setup guide.", "error")
        return redirect(url_for("dashboard.index"))


@auth_bp.get("/google/callback")
def google_callback():
    if request.args.get("error"):
        session.pop("oauth_state", None)
        session.pop("oauth_code_verifier", None)
        flash("Google authorization was cancelled. No Gmail data was accessed.", "warning")
        return redirect(url_for("dashboard.index"))

    expected_state = session.pop("oauth_state", None)
    encrypted_code_verifier = session.pop("oauth_code_verifier", None)
    received_state = request.args.get("state")
    if not expected_state or not received_state or expected_state != received_state:
        flash("Google sign-in could not be verified. Please try again.", "error")
        return redirect(url_for("dashboard.index"))
    if not encrypted_code_verifier:
        flash("Your Google sign-in expired. Click Connect Gmail and try again.", "warning")
        return redirect(url_for("dashboard.index"))

    stage = "restore PKCE verifier"
    try:
        code_verifier = decrypt_value(encrypted_code_verifier)
        flow = create_oauth_flow(
            state=expected_state,
            code_verifier=code_verifier,
        )
        stage = "exchange authorization code"
        try:
            flow.fetch_token(authorization_response=request.url)
        except Warning as exc:
            # oauthlib raises Warning when the token response contains fewer
            # scopes than the authorization request. Google supports granular
            # consent, so identity can be granted while Gmail is declined.
            if "scope has changed" in str(exc).casefold():
                raise GmailScopeNotGranted from exc
            raise
        credentials = flow.credentials
        stage = "verify Google identity"
        identity = id_token.verify_oauth2_token(
            credentials.id_token,
            GoogleRequest(),
            google_client_id(),
            # Google-issued tokens can be a few seconds ahead of a local
            # Windows clock. Keep normal signature, issuer, audience,
            # and expiry checks while allowing only small clock drift.
            clock_skew_in_seconds=10,
        )
        if not identity.get("email_verified") or not identity.get("sub") or not identity.get("email"):
            flash("Google did not provide a verified account identity.", "error")
            return redirect(url_for("dashboard.index"))
        stage = "encrypt and save credentials"
        save_account(str(identity["sub"]), str(identity["email"]), credentials)
        flash(f"Gmail connected for {identity['email']}.", "success")
    except (
        OSError,
        ValueError,
        RequestException,
        ReauthorizationRequired,
        TokenEncryptionError,
    ) as exc:
        db.session.rollback()
        current_app.logger.warning("Gmail OAuth callback failed: %s", exc)
        flash("Gmail could not be connected. Check the setup and try again.", "error")
    except InsecureTransportError:
        db.session.rollback()
        current_app.logger.warning(
            "Gmail OAuth callback rejected HTTP transport; check the local debug or HTTPS configuration."
        )
        flash(
            "Google OAuth requires HTTPS except for the local debug callback. Restart MailMind and try again.",
            "error",
        )
    except GmailScopeNotGranted:
        db.session.rollback()
        current_app.logger.warning(
            "Google OAuth completed without granting the Gmail read-only scope."
        )
        flash(
            "MailMind needs Gmail read-only permission. Try again and approve Gmail access on Google's consent screen. "
            "If Gmail access is not offered, enable the Gmail API and add the gmail.readonly scope under "
            "Google Auth Platform > Data Access.",
            "error",
        )
    except Exception as exc:
        db.session.rollback()
        current_app.logger.exception(
            "Gmail OAuth callback failed at stage=%s exception=%s",
            stage,
            type(exc).__name__,
        )
        if current_app.debug:
            flash(
                f"Gmail connection failed at {stage} ({type(exc).__name__}).",
                "error",
            )
        else:
            flash("Gmail could not be connected. Please try again.", "error")
    return redirect(url_for("dashboard.index"))


@auth_bp.post("/disconnect")
def disconnect_google():
    account = current_account()
    if account:
        db.session.delete(account)
        db.session.commit()
    session.clear()
    flash("Gmail has been disconnected and the saved token was removed.", "success")
    return redirect(url_for("dashboard.index"))

