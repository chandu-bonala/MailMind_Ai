"""Daily Gmail digest selection, Telegram delivery, and scheduler checks."""

from datetime import date, datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo

import requests
from flask import current_app, has_app_context
from sqlalchemy import select

from ..extensions import db
from ..models import (
    GoogleAccount,
    TelegramDigestDelivery,
    TelegramDigestSchedule,
    TelegramEventReminder,
    utc_now,
)
from .gmail_service import fetch_messages_for_day
from .ai_service import AIUnavailable, select_important_emails
from .google_oauth import ReauthorizationRequired, load_credentials


class TelegramConfigurationError(RuntimeError):
    pass


class TelegramDeliveryError(RuntimeError):
    pass


MAX_DELIVERY_ATTEMPTS = 3
SENDING_STALE_AFTER = timedelta(minutes=20)


def _delivery_age(delivery: TelegramDigestDelivery, now_utc: datetime) -> timedelta:
    attempted_at = delivery.attempted_at
    if attempted_at.tzinfo is None:
        attempted_at = attempted_at.replace(tzinfo=timezone.utc)
    return now_utc - attempted_at.astimezone(timezone.utc)


def _retry_delay(attempt_count: int) -> timedelta:
    """Back off failed daily sends: 5 minutes after attempt 1, then 10."""
    return timedelta(minutes=5 * (2 ** max(attempt_count - 1, 0)))


def _truncate_telegram_text(text: str, utf16_limit: int = 3800) -> str:
    """Stay within Telegram's text limit even when messages contain emoji."""
    encoded = text.encode("utf-16-le")[: utf16_limit * 2]
    return encoded.decode("utf-16-le", errors="ignore")


def _telegram_config() -> tuple[str, str]:
    token = str(current_app.config.get("TELEGRAM_BOT_TOKEN", "")).strip()
    chat_id = str(current_app.config.get("TELEGRAM_CHAT_ID", "")).strip()
    if not token or not chat_id:
        raise TelegramConfigurationError(
            "Set TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_ID in the server environment."
        )
    return token, chat_id


def send_telegram_message(text: str) -> None:
    token, chat_id = _telegram_config()
    try:
        response = requests.post(
            f"https://api.telegram.org/bot{token}/sendMessage",
            json={"chat_id": chat_id, "text": _truncate_telegram_text(text), "disable_web_page_preview": True},
            timeout=(5, 20),
        )
        data = response.json()
    except (requests.RequestException, ValueError):
        # Do not log the exception: request URLs contain the bot token.
        raise TelegramDeliveryError("Telegram could not be reached. Check server networking.") from None
    if not response.ok or not data.get("ok"):
        code = data.get("error_code")
        if code == 401 or response.status_code == 404:
            raise TelegramDeliveryError("Telegram rejected the bot token. Replace it in server settings.")
        raise TelegramDeliveryError("Telegram did not accept the message. Check the bot chat and try again.")


def _time_greeting(hour: int) -> str:
    if 5 <= hour < 12:
        return "Good morning"
    if 12 <= hour < 17:
        return "Good afternoon"
    if 17 <= hour < 22:
        return "Good evening"
    return "Hello"


def build_daily_digest(
    important_messages: list[dict],
    local_day: date,
    *,
    total_count: int | None = None,
    analyzed_count: int | None = None,
    main_messages: list[dict] | None = None,
    timezone_name: str = "Asia/Kolkata",
    greeting_name: str | None = None,
) -> str:
    """Format a digest with a time-aware greeting and deterministic counts."""
    try:
        local_now = datetime.now(ZoneInfo(timezone_name))
    except Exception:
        local_now = datetime.now(ZoneInfo("Asia/Kolkata"))
    if greeting_name is None:
        greeting_name = (
            current_app.config.get("MAILMIND_GREETING_NAME", "Chandu")
            if has_app_context()
            else "Chandu"
        )
    greeting_name = " ".join(str(greeting_name).split())[:60] or "Chandu"
    main_messages = main_messages or []
    if total_count is None:
        total_count = len(important_messages) + len(main_messages)
    if analyzed_count is None:
        analyzed_count = total_count

    lines = [
        f"{_time_greeting(local_now.hour)}, {greeting_name}!",
        "MailMind · AI inbox digest",
        f"📅 {local_day:%A, %B %d, %Y}",
        f"📬 {total_count} total Inbox emails",
        f"🤖 Gemini reviewed {analyzed_count}",
        "",
        f"⭐ Important emails ({len(important_messages)})",
    ]
    if important_messages:
        for message in important_messages:
            sender = " ".join(str(message.get("sender", "Unknown sender")).split())[:90]
            subject = " ".join(str(message.get("subject", "(No subject)")).split())[:160]
            summary = " ".join(str(message.get("ai_summary") or message.get("snippet", "")).split())[:180]
            reason = " ".join(str(message.get("ai_reason", "")).split())[:140]
            link = str(message.get("gmail_url", ""))
            lines.append(f"• {subject}\n  From: {sender}")
            if summary:
                lines.append(f"  {summary}")
            if reason:
                lines.append(f"  Why it matters: {reason}")
            if link:
                lines.append(f"  {link}")
            lines.append("")
            if len("\n".join(lines)) > 2800:
                lines.append("More important messages were omitted to fit Telegram's limit.")
                break
    else:
        lines.append("No emails were flagged as important.")

    lines.extend(["", f"📨 Other main emails ({min(len(main_messages), 5)})"])
    if main_messages:
        for message in main_messages[:5]:
            subject = " ".join(str(message.get("subject", "(No subject)")).split())[:140]
            sender = " ".join(str(message.get("sender", "Unknown sender")).split())[:70]
            lines.append(f"• {subject} — {sender}")
    else:
        lines.append("No other recent emails to list.")

    if total_count > analyzed_count:
        lines.extend(["", f"Gemini reviewed the latest {analyzed_count} of {total_count} emails."])
    return _truncate_telegram_text("\n".join(lines), utf16_limit=3800)


def _create_daily_digest(
    account: GoogleAccount, local_day: date, timezone_name: str
) -> tuple[str, int, int, int]:
    credentials = load_credentials(account)
    gmail_email, messages, total_count = fetch_messages_for_day(
        credentials,
        local_day,
        timezone_name,
        current_app.config.get("MAILMIND_DAILY_DIGEST_MAX", 200),
    )
    if gmail_email and gmail_email.casefold() != account.email.casefold():
        raise ReauthorizationRequired("The connected Gmail identity changed.")
    selected = select_important_emails(messages)
    selected_ids = {str(message.get("id", "")) for message in selected}
    for message in selected:
        message["gmail_url"] = f"https://mail.google.com/mail/u/0/#all/{message['id']}"
    main_messages = [message for message in messages if str(message.get("id", "")) not in selected_ids]
    digest = build_daily_digest(
        selected,
        local_day,
        total_count=total_count,
        analyzed_count=len(messages),
        main_messages=main_messages,
        timezone_name=timezone_name,
    )
    return digest, len(selected), len(messages), total_count


def _digest_for_account(
    account: GoogleAccount, local_day: date, timezone_name: str
) -> tuple[str, int, int, int]:
    digest, selected_count, analyzed_count, total_count = _create_daily_digest(
        account, local_day, timezone_name
    )
    send_telegram_message(digest)
    return "sent", selected_count, analyzed_count, total_count


def send_test_message() -> None:
    send_telegram_message("MailMind test: Telegram is connected. Your scheduled digest is not enabled yet.")


def send_digest_now(account: GoogleAccount, local_day: date | None = None) -> tuple[str, int, int, int]:
    """Send a manual digest preview; used by the authenticated schedule screen."""
    schedule = db.session.get(TelegramDigestSchedule, account.google_sub)
    timezone_name = schedule.timezone if schedule else "Asia/Kolkata"
    target_day = local_day or datetime.now(ZoneInfo(timezone_name)).date()
    return _digest_for_account(account, target_day, timezone_name)


def record_manual_digest_delivery(
    account: GoogleAccount,
    local_day: date,
    message_count: int,
    analyzed_count: int = 0,
    total_count: int = 0,
) -> None:
    """Log an immediate digest so the scheduled worker will not repeat it that day."""
    existing = db.session.scalar(
        select(TelegramDigestDelivery).where(
            TelegramDigestDelivery.google_sub == account.google_sub,
            TelegramDigestDelivery.local_date == local_day,
        )
    )
    if existing:
        existing.status = "sent"
        existing.message_count = message_count
        existing.analyzed_count = analyzed_count
        existing.total_count = total_count
        existing.attempted_at = utc_now()
        existing.completed_at = utc_now()
        db.session.commit()
        return
    now = utc_now()
    db.session.add(TelegramDigestDelivery(
        google_sub=account.google_sub,
        local_date=local_day,
        status="sent",
        message_count=message_count,
        analyzed_count=analyzed_count,
        total_count=total_count,
        attempted_at=now,
        completed_at=now,
    ))
    db.session.commit()


def process_due_schedules() -> int:
    """Process schedules due now. Run from one dedicated scheduler process."""
    if not current_app.config.get("TELEGRAM_BOT_TOKEN") or not current_app.config.get("TELEGRAM_CHAT_ID"):
        current_app.logger.error("Daily Telegram scheduler is missing bot credentials; no digests sent.")
        return 0
    schedules = list(db.session.scalars(
        select(TelegramDigestSchedule).where(TelegramDigestSchedule.enabled.is_(True))
    ))
    processed = 0
    for schedule in schedules:
        try:
            zone = ZoneInfo(schedule.timezone)
            now = datetime.now(zone)
            scheduled_time = time.fromisoformat(schedule.send_time)
            if schedule.frequency == "once":
                if schedule.send_date and now.date() > schedule.send_date:
                    schedule.enabled = False
                    db.session.commit()
                    continue
                if not schedule.send_date or now.date() != schedule.send_date:
                    continue
            elif schedule.frequency == "weekdays" and now.weekday() >= 5:
                continue
            elif now.date() < schedule.start_date:
                continue
            if now.time().replace(tzinfo=None) < scheduled_time:
                continue
            existing = db.session.scalar(
                select(TelegramDigestDelivery).where(
                    TelegramDigestDelivery.google_sub == schedule.google_sub,
                    TelegramDigestDelivery.local_date == now.date(),
                )
            )
            if existing:
                if existing.status == "sent":
                    continue
                now_utc = utc_now()
                age = _delivery_age(existing, now_utc)
                if existing.status == "sending":
                    # A worker may have died mid-delivery. Keep the sending
                    # lease long enough to avoid overlapping attempts, then
                    # recover it through the same bounded retry policy.
                    if age < SENDING_STALE_AFTER:
                        continue
                    existing.status = "failed"
                    existing.completed_at = now_utc
                    db.session.commit()
                if existing.status != "failed":
                    continue
                attempts = existing.attempt_count or 0
                if attempts >= MAX_DELIVERY_ATTEMPTS or age < _retry_delay(attempts):
                    continue
                delivery = existing
                delivery.status = "sending"
                delivery.attempt_count = attempts + 1
                delivery.attempted_at = now_utc
                delivery.completed_at = None
            else:
                delivery = TelegramDigestDelivery(
                    google_sub=schedule.google_sub,
                    local_date=now.date(),
                    status="sending",
                    attempt_count=1,
                    attempted_at=utc_now(),
                )
                db.session.add(delivery)
            db.session.commit()
            delivery_id = delivery.id
            account = db.session.get(GoogleAccount, schedule.google_sub)
            if not account:
                delivery.status = "failed"
                delivery.completed_at = utc_now()
                db.session.commit()
                continue
            try:
                _, count, analyzed_count, total_count = _digest_for_account(account, now.date(), schedule.timezone)
                delivery.status = "sent"
                delivery.message_count = count
                delivery.analyzed_count = analyzed_count
                delivery.total_count = total_count
                delivery.completed_at = utc_now()
                if schedule.frequency == "once":
                    schedule.enabled = False
                db.session.commit()
                processed += 1
            except Exception as exc:
                db.session.rollback()
                delivery = db.session.get(TelegramDigestDelivery, delivery_id)
                if delivery:
                    delivery.status = "failed"
                    delivery.completed_at = utc_now()
                    db.session.commit()
                current_app.logger.error(
                    "Telegram daily digest failed for account=%s error_type=%s",
                    schedule.google_sub, type(exc).__name__,
                )
        except Exception as exc:
            db.session.rollback()
            current_app.logger.error(
                "Telegram schedule evaluation failed for account=%s error_type=%s",
                schedule.google_sub, type(exc).__name__,
            )
    return processed


def process_due_reminders() -> int:
    """Send pending event reminders as their five-minute window opens."""
    if not current_app.config.get("TELEGRAM_BOT_TOKEN") or not current_app.config.get("TELEGRAM_CHAT_ID"):
        return 0

    now = utc_now()
    stale = list(db.session.scalars(
        select(TelegramEventReminder).where(
            TelegramEventReminder.status == "pending",
            TelegramEventReminder.event_at <= now,
        )
    ))
    for reminder in stale:
        reminder.status = "expired"
    if stale:
        db.session.commit()

    due = list(db.session.scalars(
        select(TelegramEventReminder)
        .where(
            TelegramEventReminder.status == "pending",
            TelegramEventReminder.event_at > now,
            TelegramEventReminder.event_at <= now + timedelta(minutes=5),
        )
        .order_by(TelegramEventReminder.event_at.asc())
    ))
    sent = 0
    for reminder in due:
        try:
            zone = ZoneInfo(reminder.timezone)
            event_at = reminder.event_at
            if event_at.tzinfo is None:
                event_at = event_at.replace(tzinfo=timezone.utc)
            local_event = event_at.astimezone(zone)
            send_telegram_message(
                f"⏰ Event reminder — starts soon\n"
                f"{reminder.title}\n"
                f"Time: {local_event.strftime('%A, %B %d at %I:%M %p')} ({reminder.timezone})\n"
                f"Join: {reminder.joining_url}"
            )
            reminder.status = "sent"
            reminder.sent_at = utc_now()
            db.session.commit()
            sent += 1
        except Exception as exc:
            db.session.rollback()
            current_app.logger.error(
                "Telegram event reminder failed for reminder=%s error_type=%s",
                reminder.id, type(exc).__name__,
            )
    return sent
