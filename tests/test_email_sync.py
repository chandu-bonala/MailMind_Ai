from sqlalchemy import select

from app.extensions import db
from app.models import GoogleAccount, ProcessedEmail


def normalized_email(**updates):
    message = {
        "id": "gmail-message-1",
        "thread_id": "thread-1",
        "rfc_message_id": "<message@example.com>",
        "sender": "Sender <sender@example.com>",
        "recipient": "user@example.com",
        "cc": "",
        "subject": "Interview invitation",
        "date": "Mon, 30 Nov 2026 10:00:00 +0000",
        "received_at": None,
        "snippet": "Please reply by Friday.",
        "plain_text": "Please reply by Friday.",
        "html_content": "<p>Please reply by Friday.</p>",
        "unread": True,
        "labels": ["INBOX", "UNREAD"],
        "attachments": [],
        "size_estimate": 42,
        "content_hash": "same-message-content",
        "gmail_url": "https://mail.google.com/mail/u/0/#all/gmail-message-1",
    }
    message.update(updates)
    return message


def test_sync_recent_emails_stores_normalized_record(client, app, monkeypatch):
    from app.services import email_sync

    with app.app_context():
        account = GoogleAccount(
            google_sub="google-sub",
            email="user@example.com",
            encrypted_credentials="encrypted-test-value",
        )
        db.session.add(account)
        db.session.commit()
        monkeypatch.setattr(
            email_sync,
            "fetch_recent_messages",
            lambda credentials, max_results: (account.email, [normalized_email()]),
        )

        email_sync.sync_recent_emails(account, credentials=object(), max_results=20)
        db.session.commit()

        record = db.session.get(ProcessedEmail, ("google-sub", "gmail-message-1"))
        assert record is not None
        assert record.subject == "Interview invitation"
        assert record.plain_text_body == "Please reply by Friday."
        assert record.labels == ["INBOX", "UNREAD"]


def test_sync_deduplicates_by_gmail_id_and_refreshes_labels(client, app, monkeypatch):
    from app.services import email_sync

    with app.app_context():
        account = GoogleAccount(
            google_sub="google-sub",
            email="user@example.com",
            encrypted_credentials="encrypted-test-value",
        )
        db.session.add(account)
        db.session.commit()
        current = normalized_email()
        monkeypatch.setattr(
            email_sync,
            "fetch_recent_messages",
            lambda credentials, max_results: (account.email, [current]),
        )

        email_sync.sync_recent_emails(account, credentials=object())
        db.session.commit()
        current["unread"] = False
        current["labels"] = ["INBOX"]
        email_sync.sync_recent_emails(account, credentials=object())
        db.session.commit()

        records = db.session.scalars(
            select(ProcessedEmail).where(ProcessedEmail.google_sub == "google-sub")
        ).all()
        assert len(records) == 1
        assert records[0].is_unread is False
        assert records[0].labels == ["INBOX"]
