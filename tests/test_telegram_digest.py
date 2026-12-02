from datetime import date
from datetime import timedelta
from unittest.mock import Mock

import pytest

from app.extensions import db
from app.models import GoogleAccount, TelegramDigestSchedule
from app.services.ai_service import select_important_emails
from app.services.telegram_digest import (
    TelegramConfigurationError,
    TelegramDeliveryError,
    build_daily_digest,
    send_telegram_message,
)


def test_digest_formats_no_mail_and_selected_messages():
    empty = build_daily_digest([], date(2026, 12, 3))
    assert "Gemini found no messages" in empty

    digest = build_daily_digest(
        [{"sender": "Alex <alex@example.com>", "subject": "Review", "snippet": "Please review", "gmail_url": "https://mail.google.com/mail/u/0/#all/m1"}],
        date(2026, 12, 3),
    )
    assert "Review" in digest
    assert "Alex <alex@example.com>" in digest
    assert "https://mail.google.com" in digest


def test_gemini_selects_only_returned_known_message_ids(app, monkeypatch):
    app.config["GEMINI_API_KEY"] = "test-key"
    response = Mock(ok=True)
    response.raise_for_status.return_value = None
    response.json.return_value = {"candidates": [{"content": {"parts": [{"text": '{"selected":[{"id":"m2","reason":"Needs a reply today","summary":"Review the proposal","urgency":"high"},{"id":"unknown","reason":"bad","summary":"bad","urgency":"normal"}]}' }]}}]}
    post = Mock(return_value=response)
    monkeypatch.setattr("app.services.ai_service.requests.post", post)
    messages = [{"id": "m1", "subject": "Newsletter"}, {"id": "m2", "subject": "Proposal"}]
    with app.app_context():
        selected = select_important_emails(messages)
    assert [message["id"] for message in selected] == ["m2"]
    assert selected[0]["ai_reason"] == "Needs a reply today"
    payload = post.call_args.kwargs["json"]
    assert payload["generationConfig"]["responseMimeType"] == "application/json"


def test_telegram_delivery_requires_private_server_config(app):
    with app.app_context(), pytest.raises(TelegramConfigurationError):
        send_telegram_message("hello")


def test_telegram_delivery_uses_configured_bot_and_chat(app, monkeypatch):
    app.config["TELEGRAM_BOT_TOKEN"] = "test-token"
    app.config["TELEGRAM_CHAT_ID"] = "12345"
    response = Mock(ok=True)
    response.json.return_value = {"ok": True}
    post = Mock(return_value=response)
    monkeypatch.setattr("app.services.telegram_digest.requests.post", post)

    with app.app_context():
        send_telegram_message("daily digest")

    assert post.call_args.kwargs["json"]["chat_id"] == "12345"
    assert post.call_args.kwargs["json"]["text"] == "daily digest"


def test_telegram_rejection_returns_safe_error_without_echoing_token(app, monkeypatch):
    app.config["TELEGRAM_BOT_TOKEN"] = "secret-test-token"
    app.config["TELEGRAM_CHAT_ID"] = "12345"
    response = Mock(ok=False, status_code=401)
    response.json.return_value = {"ok": False, "error_code": 401, "description": "Unauthorized"}
    monkeypatch.setattr("app.services.telegram_digest.requests.post", Mock(return_value=response))

    with app.app_context(), pytest.raises(TelegramDeliveryError) as error:
        send_telegram_message("daily digest")

    assert "secret-test-token" not in str(error.value)


def test_schedule_page_is_available_without_gmail(client):
    response = client.get("/schedule")
    assert response.status_code == 200
    assert b"Connect Gmail to plan a digest" in response.data


def test_connected_schedule_page_renders_and_saves_disabled_schedule(client, app):
    with app.app_context():
        db.session.add(GoogleAccount(
            google_sub="telegram-schedule-user",
            email="digest@example.com",
            encrypted_credentials="unused",
        ))
        db.session.commit()
    with client.session_transaction() as state:
        state["account_sub"] = "telegram-schedule-user"

    page = client.get("/schedule")
    assert page.status_code == 200
    assert b"When should it arrive?" in page.data
    assert b"Gemini reviews" in page.data

    response = client.post("/schedule", data={"send_time": "07:00", "timezone": "Asia/Kolkata"})
    assert response.status_code == 302
    with app.app_context():
        schedule = db.session.get(TelegramDigestSchedule, "telegram-schedule-user")
        assert schedule is not None
        assert schedule.enabled is False
        assert schedule.send_time == "07:00"


def test_schedule_saves_single_date_mode(client, app):
    with app.app_context():
        db.session.add(GoogleAccount(google_sub="once-user", email="once@example.com", encrypted_credentials="unused"))
        db.session.commit()
    with client.session_transaction() as state:
        state["account_sub"] = "once-user"
    target = (date.today() + timedelta(days=3)).isoformat()
    response = client.post("/schedule", data={"frequency": "once", "send_date": target, "send_time": "07:00", "timezone": "Asia/Kolkata"})
    assert response.status_code == 302
    with app.app_context():
        schedule = db.session.get(TelegramDigestSchedule, "once-user")
        assert schedule.frequency == "once"
        assert schedule.send_date.isoformat() == target
