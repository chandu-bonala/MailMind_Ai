"""Read-only Gmail API access and message normalization."""

from datetime import date, datetime, timedelta, timezone
from typing import Any
from zoneinfo import ZoneInfo

from google.auth.transport.requests import AuthorizedSession

from .email_processing import normalize_email

GMAIL_API_ROOT = "https://gmail.googleapis.com/gmail/v1/users/me"


def _get_json(http: AuthorizedSession, url: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
    """Make one authenticated Gmail REST call without discovery-document lookup."""
    response = http.get(url, params=params, timeout=(5, 30))
    response.raise_for_status()
    result = response.json()
    if not isinstance(result, dict):
        raise ValueError("Gmail returned an unexpected response.")
    return result


def normalize_message(message: dict[str, Any]) -> dict[str, Any]:
    """Normalize one Gmail API message for the dashboard and persistence."""
    return normalize_email(message)


def fetch_recent_messages(
    credentials: Any, max_results: int = 20
) -> tuple[str, list[dict[str, Any]]]:
    """Fetch and normalize recent inbox messages without downloading attachments."""
    messages: list[dict[str, Any]] = []
    with AuthorizedSession(credentials) as http:
        profile = _get_json(http, f"{GMAIL_API_ROOT}/profile")
        result = _get_json(
            http,
            f"{GMAIL_API_ROOT}/messages",
            {"labelIds": "INBOX", "maxResults": max_results},
        )

        for item in result.get("messages") or []:
            message_id = item.get("id") if isinstance(item, dict) else None
            if not message_id:
                continue
            message = _get_json(
                http,
                f"{GMAIL_API_ROOT}/messages/{message_id}",
                {"format": "full"},
            )
            messages.append(normalize_message(message))

    return str(profile.get("emailAddress") or ""), messages


def fetch_messages_for_day(
    credentials: Any, local_day: date, timezone_name: str, max_results: int = 200
) -> tuple[str, list[dict[str, Any]], int]:
    """Fetch an analyzed sample and exact total for a local calendar day.

    Gmail's date search is deliberately wider than one local day. Metadata
    timestamps are checked for every match to count the exact local-day total;
    full bodies are fetched only for the bounded analysis sample.
    """
    zone = ZoneInfo(timezone_name)
    # Search a wider Gmail date window, then apply the exact local-day boundary
    # using each message's internal timestamp to avoid Gmail timezone ambiguity.
    query = (
        f"in:inbox "
        f"after:{(local_day - timedelta(days=1)):%Y/%m/%d} "
        f"before:{(local_day + timedelta(days=2)):%Y/%m/%d}"
    )
    page_token = None
    messages: list[dict[str, Any]] = []
    total_count = 0
    with AuthorizedSession(credentials) as http:
        profile = _get_json(http, f"{GMAIL_API_ROOT}/profile")
        while True:
            params: dict[str, Any] = {
                "q": query,
                "maxResults": 100,
            }
            if page_token:
                params["pageToken"] = page_token
            response = _get_json(http, f"{GMAIL_API_ROOT}/messages", params)
            for item in response.get("messages") or []:
                message_id = item.get("id") if isinstance(item, dict) else None
                if not message_id:
                    continue
                metadata = _get_json(
                    http,
                    f"{GMAIL_API_ROOT}/messages/{message_id}",
                    {
                        "format": "metadata",
                        "metadataHeaders": ["From", "To", "Cc", "Subject", "Date"],
                    },
                )
                received_at = _received_at_for_message(metadata)
                if not received_at or received_at.astimezone(zone).date() != local_day:
                    continue
                total_count += 1
                if len(messages) >= max_results:
                    continue
                full_message = _get_json(
                    http,
                    f"{GMAIL_API_ROOT}/messages/{message_id}",
                    {"format": "full"},
                )
                messages.append(normalize_message(full_message))
            page_token = response.get("nextPageToken")
            if not page_token:
                break
    messages.sort(key=lambda item: item.get("received_at") or datetime.min.replace(tzinfo=timezone.utc), reverse=True)
    return str(profile.get("emailAddress") or ""), messages, total_count


def _received_at_for_message(message: dict[str, Any]) -> datetime | None:
    """Read Gmail's millisecond timestamp without parsing the message body."""
    try:
        return datetime.fromtimestamp(int(message["internalDate"]) / 1000, tz=timezone.utc)
    except (KeyError, TypeError, ValueError, OSError, OverflowError):
        return None
