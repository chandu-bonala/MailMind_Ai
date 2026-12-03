from datetime import date, datetime
from zoneinfo import ZoneInfo

from app.services import gmail_service
from app.services.gmail_service import fetch_messages_for_day, fetch_recent_messages, normalize_message


def test_normalizes_gmail_headers_and_unread_label():
    message = {
        "id": "message-123",
        "threadId": "thread-456",
        "labelIds": ["INBOX", "UNREAD"],
        "snippet": "The first lines of the message",
        "payload": {
            "headers": [
                {"name": "From", "value": "Recruiter <jobs@example.com>"},
                {"name": "To", "value": "person@example.com"},
                {"name": "Subject", "value": "Interview invitation"},
                {"name": "Date", "value": "Mon, 30 Nov 2026 10:00:00 +0000"},
            ]
        },
    }

    result = normalize_message(message)

    assert result["sender"] == "Recruiter <jobs@example.com>"
    assert result["subject"] == "Interview invitation"
    assert result["unread"] is True
    assert result["gmail_url"].endswith("#all/message-123")


def test_normalizes_missing_headers_and_empty_subject():
    result = normalize_message({"id": "message-789", "payload": {"headers": []}})

    assert result["sender"] == "Unknown sender"
    assert result["subject"] == "(No subject)"
    assert result["date"] == ""
    assert result["unread"] is False


class FakeResponse:
    def __init__(self, payload):
        self.payload = payload

    def raise_for_status(self):
        return None

    def json(self):
        return self.payload


class FakeAuthorizedSession:
    def __init__(self, responses):
        self.responses = responses
        self.calls = []

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return None

    def get(self, url, params=None, timeout=None):
        self.calls.append((url, params or {}))
        return FakeResponse(self.responses[url.rsplit("/", 1)[-1]])


def gmail_message(message_id, internal_date):
    return {
        "id": message_id,
        "threadId": "thread-1",
        "internalDate": str(internal_date),
        "labelIds": ["INBOX"],
        "snippet": "A short preview",
        "payload": {
            "headers": [
                {"name": "From", "value": "Sender <sender@example.com>"},
                {"name": "Subject", "value": message_id},
            ],
            "mimeType": "text/plain",
            "body": {"data": "SGVsbG8"},
        },
    }


def test_fetch_recent_messages_uses_authenticated_rest_api(monkeypatch):
    session = FakeAuthorizedSession({
        "profile": {"emailAddress": "person@example.com"},
        "messages": {"messages": [{"id": "recent-1"}]},
        "recent-1": gmail_message("recent-1", 1_795_000_000_000),
    })
    monkeypatch.setattr(gmail_service, "AuthorizedSession", lambda credentials: session)

    email, messages = fetch_recent_messages(object(), max_results=5)

    assert email == "person@example.com"
    assert [message["subject"] for message in messages] == ["recent-1"]
    assert any(url.endswith("/messages") and params.get("labelIds") == "INBOX" for url, params in session.calls)


def test_fetch_messages_for_day_filters_by_local_timezone(monkeypatch):
    zone = ZoneInfo("Asia/Kolkata")
    in_day = int(datetime(2026, 12, 3, 0, 30, tzinfo=zone).timestamp() * 1000)
    outside_day = int(datetime(2026, 12, 2, 23, 30, tzinfo=zone).timestamp() * 1000)
    session = FakeAuthorizedSession({
        "profile": {"emailAddress": "person@example.com"},
        "messages": {"messages": [{"id": "in-day"}, {"id": "outside-day"}]},
        "in-day": gmail_message("in-day", in_day),
        "outside-day": gmail_message("outside-day", outside_day),
    })
    monkeypatch.setattr(gmail_service, "AuthorizedSession", lambda credentials: session)

    email, messages, total_count = fetch_messages_for_day(object(), date(2026, 12, 3), "Asia/Kolkata", max_results=10)

    assert email == "person@example.com"
    assert [message["id"] for message in messages] == ["in-day"]
    assert total_count == 1
    list_params = next(params for url, params in session.calls if url.endswith("/messages"))
    assert "in:inbox" in list_params["q"]

