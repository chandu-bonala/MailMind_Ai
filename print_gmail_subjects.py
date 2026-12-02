"""Print subjects for the five most recent Gmail inbox messages."""

from app import create_app
from app.extensions import db
from app.models import GoogleAccount
from app.services.gmail_service import fetch_recent_messages
from app.services.google_oauth import load_credentials


def main() -> None:
    app = create_app()
    with app.app_context():
        accounts = db.session.execute(
            db.select(GoogleAccount).order_by(GoogleAccount.connected_at.desc())
        ).scalars().all()
        if not accounts:
            raise SystemExit("No Gmail account is connected. Connect Gmail in MailMind first.")
        if len(accounts) > 1:
            raise SystemExit(
                "More than one Gmail account is connected. Disconnect the unused account, then retry."
            )

        credentials = load_credentials(accounts[0])
        _, messages = fetch_recent_messages(credentials, max_results=5)

    if not messages:
        print("No messages found in the Gmail inbox.")
        return

    print("Latest Gmail subjects:")
    for index, message in enumerate(messages, start=1):
        subject = " ".join(message["subject"].split())
        print(f"{index}. {subject}")


if __name__ == "__main__":
    main()
