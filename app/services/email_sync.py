"""Persist normalized Gmail messages and refresh changing message metadata."""

from typing import Any

from sqlalchemy import select

from ..extensions import db
from ..models import GoogleAccount, ProcessedEmail, utc_now
from .email_processing import detect_duplicate_email
from .gmail_service import fetch_recent_messages


def _content_fields(message: dict[str, Any]) -> dict[str, Any]:
    return {
        "thread_id": message["thread_id"],
        "rfc_message_id": message["rfc_message_id"],
        "sender": message["sender"],
        "recipient": message["recipient"],
        "cc": message["cc"],
        "subject": message["subject"],
        "raw_date": message["date"],
        "received_at": message["received_at"],
        "plain_text_body": message["plain_text"],
        "sanitized_html_body": message["html_content"],
        "attachments": message["attachments"],
        "size_estimate": message["size_estimate"],
        "content_hash": message["content_hash"],
    }


def sync_recent_emails(
    account: GoogleAccount, credentials: Any, max_results: int = 20
) -> tuple[str, list[dict[str, Any]]]:
    """Fetch, normalize and upsert recent messages for a single Gmail account."""
    gmail_email, messages = fetch_recent_messages(credentials, max_results)
    ids = {message["id"] for message in messages}
    existing_by_id: dict[str, ProcessedEmail] = {}
    if ids:
        existing_records = db.session.scalars(
            select(ProcessedEmail).where(
                ProcessedEmail.google_sub == account.google_sub,
                ProcessedEmail.gmail_message_id.in_(ids),
            )
        )
        existing_by_id = {record.gmail_message_id: record for record in existing_records}

    existing_ids = set(existing_by_id)
    synced_at = utc_now()
    for message in messages:
        message_id = message["id"]
        record = existing_by_id.get(message_id)
        duplicate = detect_duplicate_email(message, existing_ids)
        if not duplicate:
            record = ProcessedEmail(
                google_sub=account.google_sub,
                gmail_message_id=message_id,
            )
            db.session.add(record)
        if not duplicate or record.content_hash != message["content_hash"]:
            for field, value in _content_fields(message).items():
                setattr(record, field, value)
        record.snippet = message["snippet"]
        record.is_unread = message["unread"]
        record.labels = message["labels"]
        record.synced_at = synced_at

    db.session.flush()
    return gmail_email, messages
