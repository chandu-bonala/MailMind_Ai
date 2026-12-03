from datetime import date, timedelta
from unittest.mock import Mock

import pytest

from app.extensions import db
from app.models import GoogleAccount, TelegramDigestDelivery, TelegramDigestSchedule, utc_now
from app.services.ai_service import select_important_emails
from app.services.telegram_digest import (
    TelegramConfigurationError,
    TelegramDeliveryError,
    build_daily_digest,
    send_telegram_message,
)


def test_digest_formats_no_mail_and_selected_messages():
    empty = build_daily_digest([], date(2026, 12, 3), total_count=0, analyzed_count=0)
    assert "No emails were flagged as important" in empty
    assert "0 total Inbox emails" in empty

    named = build_daily_digest(
        [], date(2026, 12, 3), total_count=12, analyzed_count=10,
        greeting_name="Chandu", timezone_name="Asia/Kolkata",
    )
    assert any(greeting in named for greeting in ("Good morning, Chandu!", "Good afternoon, Chandu!", "Good evening, Chandu!", "Hello, Chandu!"))
    assert "Thursday, December 03, 2026" in named
    assert "12 total Inbox emails" in named
    assert "Gemini reviewed 10" in named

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


def test_failed_scheduled_digest_uses_backoff_then_succeeds(app, monkeypatch):
    from zoneinfo import ZoneInfo
    from app.services import telegram_digest

    app.config["TELEGRAM_BOT_TOKEN"] = "test-token"
    app.config["TELEGRAM_CHAT_ID"] = "test-chat"
    today = utc_now().astimezone(ZoneInfo("Asia/Kolkata")).date()
    with app.app_context():
        account = GoogleAccount(
            google_sub="retry-user",
            email="retry@example.com",
            encrypted_credentials="unused",
        )
        schedule = TelegramDigestSchedule(
            google_sub="retry-user",
            enabled=True,
            frequency="daily",
            send_time="00:00",
            timezone="Asia/Kolkata",
            start_date=today,
        )
        delivery = TelegramDigestDelivery(
            google_sub="retry-user",
            local_date=today,
            status="failed",
            attempt_count=1,
            attempted_at=utc_now() - timedelta(minutes=1),
        )
        db.session.add_all([account, schedule, delivery])
        db.session.commit()

        digest_call = Mock(return_value=("sent", 2, 5, 8))
        monkeypatch.setattr(telegram_digest, "_digest_for_account", digest_call)
        assert telegram_digest.process_due_schedules() == 0
        assert digest_call.call_count == 0

        delivery.attempted_at = utc_now() - timedelta(minutes=6)
        db.session.commit()
        assert telegram_digest.process_due_schedules() == 1
        db.session.refresh(delivery)
        assert delivery.status == "sent"
        assert delivery.attempt_count == 2
        assert delivery.message_count == 2
        assert delivery.analyzed_count == 5
        assert delivery.total_count == 8


def test_telegram_bot_resolves_date_followups(app):
    from app.services.telegram_bot import _resolve_request

    today = date(2026, 12, 3)
    assert _resolve_request("/today", today, None) == ("digest", today)
    assert _resolve_request("/yesterday", today, None) == ("digest", date(2026, 12, 2))
    assert _resolve_request("/digest 2026-11-25", today, None) == ("digest", date(2026, 11, 25))
    assert _resolve_request("the day before that", today, date(2026, 12, 1)) == ("digest", date(2026, 11, 30))
    assert _resolve_request("the day after that", today, date(2026, 12, 1)) == ("digest", date(2026, 12, 2))


def test_telegram_bot_help_contains_instructions(app):
    from app.services.telegram_bot import _help_message

    with app.app_context():
        help_text = _help_message("Asia/Kolkata")
    assert "Good " in help_text or "Hello, Chandu!" in help_text
    assert "/digest 2026-12-03" in help_text
    assert "the day before that" in help_text


def test_telegram_bot_sends_requested_date_and_persists_followup_context(app, monkeypatch):
    from app.models import TelegramBotState
    from app.services import telegram_bot

    target = date(2026, 12, 2)
    account = object()
    sent = Mock()
    recorded = Mock()
    monkeypatch.setattr(telegram_bot, "_account_and_timezone", Mock(return_value=(account, "Asia/Kolkata")))
    monkeypatch.setattr(telegram_bot, "_resolve_request", Mock(return_value=("digest", target)))
    monkeypatch.setattr(
        telegram_bot, "_create_daily_digest",
        Mock(return_value=("digest body", 1, 4, 9)),
    )
    monkeypatch.setattr(telegram_bot, "send_telegram_message", sent)
    monkeypatch.setattr(telegram_bot, "record_manual_digest_delivery", recorded)

    with app.app_context():
        state = TelegramBotState(chat_id="test-chat")
        db.session.add(state)
        db.session.commit()
        telegram_bot._handle_message("yesterday", state)
        assert state.last_requested_date == target
        assert db.session.get(TelegramBotState, "test-chat").last_requested_date == target

    sent.assert_called_once_with("digest body")
    recorded.assert_called_once_with(account, target, 1, 4, 9)
