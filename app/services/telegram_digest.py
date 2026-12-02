"""Daily Gmail digest selection, Telegram delivery, and scheduler checks."""

from datetime import date, datetime, time
from zoneinfo import ZoneInfo

import requests
from flask import current_app
from sqlalchemy import select

from ..extensions import db
from ..models import GoogleAccount, TelegramDigestDelivery, TelegramDigestSchedule, utc_now
from .gmail_service import fetch_messages_for_day
from .ai_service import AIUnavailable, select_important_emails
from .google_oauth import ReauthorizationRequired, load_credentials


class TelegramConfigurationError(RuntimeError):
    pass


class TelegramDeliveryError(RuntimeError):
    pass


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


def build_daily_digest(messages: list[dict], local_day: date) -> str:
    if not messages:
        return f"MailMind · AI inbox digest\n{local_day:%A, %B %d}\n\nGemini found no messages that need your attention today."
    lines = ["MailMind · AI inbox digest", f"{local_day:%A, %B %d} · {len(messages)} selected by Gemini", ""]
    for message in messages:
        sender = " ".join(str(message.get("sender", "Unknown sender")).split())[:90]
        subject = " ".join(str(message.get("subject", "(No subject)")).split())[:160]
        snippet = " ".join(str(message.get("ai_summary") or message.get("snippet", "")).split())[:220]
        reason = " ".join(str(message.get("ai_reason", "")).split())[:180]
        link = str(message.get("gmail_url", ""))
        lines.append(f"• {subject}\n  From: {sender}")
        if snippet:
            lines.append(f"  {snippet}")
        if reason:
            lines.append(f"  Why it matters: {reason}")
        if link:
            lines.append(f"  {link}")
        lines.append("")
        if len("\n".join(lines)) > 3600:
            lines.append("Some remaining messages were omitted to fit Telegram's message limit.")
            break
    return "\n".join(lines)[:3900]


def _digest_for_account(account: GoogleAccount, local_day: date, timezone_name: str) -> tuple[str, int, int]:
    credentials = load_credentials(account)
    gmail_email, messages = fetch_messages_for_day(
        credentials, local_day, timezone_name,
        current_app.config.get("MAILMIND_DAILY_DIGEST_MAX", 200),
    )
    if gmail_email and gmail_email.casefold() != account.email.casefold():
        raise ReauthorizationRequired("The connected Gmail identity changed.")
    selected = select_important_emails(messages)
    for message in selected:
        message["gmail_url"] = f"https://mail.google.com/mail/u/0/#all/{message['id']}"
    send_telegram_message(build_daily_digest(selected, local_day))
    return "sent", len(selected), len(messages)


def send_test_message() -> None:
    send_telegram_message("MailMind test: Telegram is connected. Your scheduled digest is not enabled yet.")


def send_digest_now(account: GoogleAccount, local_day: date | None = None) -> tuple[str, int, int]:
    """Send a manual digest preview; used by the authenticated schedule screen."""
    schedule = db.session.get(TelegramDigestSchedule, account.google_sub)
    timezone_name = schedule.timezone if schedule else "Asia/Kolkata"
    target_day = local_day or datetime.now(ZoneInfo(timezone_name)).date()
    return _digest_for_account(account, target_day, timezone_name)


def record_manual_digest_delivery(account: GoogleAccount, local_day: date, message_count: int, analyzed_count: int = 0) -> None:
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
            if existing and existing.status != "failed":
                continue
            if existing:
                delivery = existing
                delivery.status = "sending"
                delivery.attempted_at = utc_now()
                delivery.completed_at = None
            else:
                delivery = TelegramDigestDelivery(
                    google_sub=schedule.google_sub,
                    local_date=now.date(),
                    status="sending",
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
                _, count, analyzed_count = _digest_for_account(account, now.date(), schedule.timezone)
                delivery.status = "sent"
                delivery.message_count = count
                delivery.analyzed_count = analyzed_count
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
