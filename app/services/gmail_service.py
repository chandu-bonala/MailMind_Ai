"""Read-only Gmail API access and message normalization."""

from datetime import date, datetime, timedelta, timezone
from typing import Any
from zoneinfo import ZoneInfo

from googleapiclient.discovery import build

from .email_processing import normalize_email


def normalize_message(message: dict[str, Any]) -> dict[str, Any]:
    """Normalize one Gmail API message for the dashboard and persistence."""
    return normalize_email(message)


def fetch_recent_messages(
    credentials: Any, max_results: int = 20
) -> tuple[str, list[dict[str, Any]]]:
    """Fetch and normalize recent inbox messages without downloading attachments."""
    # Force the canonical Google discovery endpoint. Some packaged discovery
    # documents (or corporate proxies) return a mismatched document and cause
    # googleapiclient to report UnknownApiNameOrVersion for Gmail v1.
    gmail = build(
        "gmail", "v1", credentials=credentials, cache_discovery=False,
        static_discovery=False,
    )
    profile = gmail.users().getProfile(userId="me").execute()
    result = (
        gmail.users()
        .messages()
        .list(userId="me", labelIds=["INBOX"], maxResults=max_results)
        .execute()
    )

    messages: list[dict[str, Any]] = []
    for item in result.get("messages") or []:
        message_id = item.get("id") if isinstance(item, dict) else None
        if not message_id:
            continue
        message = (
            gmail.users()
            .messages()
            .get(userId="me", id=message_id, format="full")
            .execute()
        )
        messages.append(normalize_message(message))

    return str(profile.get("emailAddress") or ""), messages


def fetch_messages_for_day(
    credentials: Any, local_day: date, timezone_name: str, max_results: int = 200
) -> tuple[str, list[dict[str, Any]]]:
    """Fetch all inbox messages received on the chosen local calendar day."""
    zone = ZoneInfo(timezone_name)
    # Search a wider Gmail date window, then apply the exact local-day boundary
    # using each message's internal timestamp to avoid Gmail timezone ambiguity.
    query = (
        f"in:inbox "
        f"after:{(local_day - timedelta(days=1)):%Y/%m/%d} "
        f"before:{(local_day + timedelta(days=2)):%Y/%m/%d}"
    )
    gmail = build(
        "gmail", "v1", credentials=credentials, cache_discovery=False,
        static_discovery=False,
    )
    profile = gmail.users().getProfile(userId="me").execute()
    message_refs: list[dict[str, Any]] = []
    page_token = None
    while len(message_refs) < max_results:
        response = gmail.users().messages().list(
            userId="me", q=query, maxResults=min(100, max_results - len(message_refs)),
            pageToken=page_token,
        ).execute()
        message_refs.extend(response.get("messages") or [])
        page_token = response.get("nextPageToken")
        if not page_token:
            break

    messages: list[dict[str, Any]] = []
    for item in message_refs:
        message_id = item.get("id") if isinstance(item, dict) else None
        if not message_id:
            continue
        message = gmail.users().messages().get(
            userId="me", id=message_id, format="full"
        ).execute()
        normalized = normalize_message(message)
        received_at = normalized.get("received_at")
        if isinstance(received_at, datetime):
            if received_at.astimezone(zone).date() == local_day:
                messages.append(normalized)
    messages.sort(key=lambda item: item.get("received_at") or datetime.min.replace(tzinfo=timezone.utc), reverse=True)
    return str(profile.get("emailAddress") or ""), messages
