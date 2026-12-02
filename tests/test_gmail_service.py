from app.services.gmail_service import normalize_message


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

