"""Authorized Telegram chat commands for requesting Gmail digests by date."""

from __future__ import annotations

import json
import re
from datetime import date, datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

import requests
from flask import current_app
from sqlalchemy import select

from ..extensions import db
from ..models import GoogleAccount, ProcessedEmail, TelegramBotState, TelegramDigestSchedule, utc_now
from .ai_service import AIUnavailable
from .google_oauth import ReauthorizationRequired
from .telegram_digest import (
    TelegramConfigurationError,
    TelegramDeliveryError,
    _create_daily_digest,
    _telegram_config,
    record_manual_digest_delivery,
    send_telegram_message,
)


def _help_message(timezone_name: str) -> str:
    now = datetime.now(ZoneInfo(timezone_name))
    name = current_app.config.get("MAILMIND_GREETING_NAME", "Chandu") or "Chandu"
    greeting = "Good morning" if 5 <= now.hour < 12 else (
        "Good afternoon" if 12 <= now.hour < 17 else (
            "Good evening" if 17 <= now.hour < 22 else "Hello"
        )
    )
    return (
        f"{greeting}, {name}! I'm your MailMind Gmail digest bot.\n\n"
        "Ask me for a date in plain language or use:\n"
        "/today — today's Inbox digest\n"
        "/yesterday — yesterday's digest\n"
        "/digest 2026-12-03 — a specific date\n"
        "/last — repeat the last requested date\n"
        "“the day before that” — go back one day from the last request\n"
        "/email induction — find an email by subject and send its details\n"
        "“show email about induction” — search a subject in plain language\n"
        "/help — show these instructions\n\n"
        "Each digest shows total Inbox emails, Gemini-reviewed important messages, "
        "and up to five other recent subjects. Email lookup sends the sender, date, message text, "
        "and a direct Gmail link. Event reminders are created in MailMind under Reminders and arrive "
        "in this chat five minutes before the event."
    )


def _email_subject_query(text: str) -> str | None:
    """Recognize explicit email-subject lookup commands and simple natural requests."""
    cleaned = " ".join(text.strip().split())
    normalized = cleaned.casefold()
    for command in ("/email", "/subject", "/mail"):
        if normalized == command:
            return ""
        if normalized.startswith(command + " "):
            return cleaned[len(command):].strip().strip('"“”')

    patterns = (
        r"^(?:what(?:'s| is) the (?:content|body|details?) of|show me the (?:content|body|details?) of)\s+(?:the\s+)?(?:email|mail|message)\s+(?:with\s+)?(?:subject\s*(?:is|:)?\s*)?(.+)$",
        r"^(?:show|find|search|open|read|details? for|tell me about)(?: me)?\s+(?:the\s+)?(?:email|mail|message)\s+(?:with\s+)?(?:subject\s*(?:is|:)?\s*)?(.+)$",
        r"^(?:what does|what is in|details of)\s+(?:the\s+)?(?:email|mail|message)\s+(?:with\s+)?(?:subject\s*(?:is|:)?\s*)?(.+)$",
        r"^(?:email|mail|message)\s+subject\s*:\s*(.+)$",
    )
    for pattern in patterns:
        match = re.match(pattern, cleaned, re.IGNORECASE)
        if match:
            return match.group(1).strip().strip('"“”')
    return None


def _send_email_details(subject_query: str, account: GoogleAccount) -> None:
    if not subject_query:
        send_telegram_message("Tell me the subject to search for. Example: /email induction")
        return
    escaped = subject_query.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    matches = list(db.session.scalars(
        select(ProcessedEmail)
        .where(
            ProcessedEmail.google_sub == account.google_sub,
            ProcessedEmail.subject.ilike(f"%{escaped}%", escape="\\"),
        )
        .order_by(ProcessedEmail.received_at.desc())
        .limit(6)
    ))
    if not matches:
        send_telegram_message(
            f"I couldn't find a synced email with subject matching: {subject_query}. "
            "Sync your inbox in MailMind, then try /email <subject>."
        )
        return
    if len(matches) > 1:
        exact = [item for item in matches if item.subject.casefold() == subject_query.casefold()]
        if len(exact) == 1:
            matches = exact
        else:
            options = "\n".join(
                f"• {item.subject} — {item.raw_date or 'date unavailable'}"
                for item in matches[:5]
            )
            send_telegram_message(
                f"I found multiple matching emails. Try /email with a more specific subject:\n{options}"
            )
            return

    email = matches[0]
    body = email.plain_text_body.strip() or "No text content is available for this email."
    body_limit = 2500
    was_shortened = len(body) > body_limit
    body = body[:body_limit]
    gmail_url = f"https://mail.google.com/mail/u/0/#all/{email.gmail_message_id}"
    message = (
        f"✉ {email.subject}\n"
        f"From: {email.sender}\n"
        f"Date: {email.raw_date or 'Unknown'}\n"
        f"Open in Gmail: {gmail_url}\n\n"
        f"{body}"
    )
    if was_shortened:
        message += "\n\n[Email text shortened for Telegram. Open in Gmail for the full message.]"
    send_telegram_message(message)


def _parse_explicit_date(text: str, today: date) -> date | None:
    match = re.search(r"\b(20\d{2}-\d{2}-\d{2})\b", text)
    if match:
        try:
            return date.fromisoformat(match.group(1))
        except ValueError:
            return None

    cleaned = re.sub(r"\b(\d{1,2})(st|nd|rd|th)\b", r"\1", text.casefold())
    formats = (
        "%B %d %Y", "%b %d %Y", "%d %B %Y", "%d %b %Y", "%Y/%m/%d", "%d-%m-%Y",
        "%B %d", "%b %d", "%d %B", "%d %b",
    )
    for fmt in formats:
        try:
            parsed = datetime.strptime(cleaned.strip(" ,.!?"), fmt).date()
            if "%Y" not in fmt:
                parsed = parsed.replace(year=today.year)
            return parsed
        except ValueError:
            continue
    return None


def _interpret_with_gemini(text: str, today: date, last_date: date | None) -> tuple[str, date | None]:
    api_key = current_app.config.get("GEMINI_API_KEY", "")
    if not api_key:
        raise AIUnavailable("Gemini is not configured to understand that date request. Use /help for date commands.")
    model = current_app.config.get("GEMINI_MODEL", "gemini-3.8-flash")
    schema = {
        "type": "OBJECT",
        "properties": {
            "action": {"type": "STRING", "enum": ["digest", "help", "unknown"]},
            "date": {"type": "STRING"},
        },
        "required": ["action", "date"],
    }
    prompt = (
        "Interpret this Telegram message only as a request for a Gmail digest date or bot help. "
        "Return action digest with date in YYYY-MM-DD, help, or unknown. Never invent a future date. "
        f"The user's local date is {today.isoformat()}; the previous requested date is "
        f"{last_date.isoformat() if last_date else 'not set'}. "
        "For 'before that' or 'the previous day', subtract one day from the previous requested date; "
        "if no previous date is set, use yesterday. Do not answer questions about email contents.\n"
        f"Telegram message: {text[:800]}"
    )
    try:
        response = requests.post(
            f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent",
            headers={"x-goog-api-key": api_key},
            json={
                "contents": [{"role": "user", "parts": [{"text": prompt}]}],
                "generationConfig": {
                    "temperature": 0,
                    "maxOutputTokens": 120,
                    "responseMimeType": "application/json",
                    "responseSchema": schema,
                },
            },
            timeout=(5, 20),
        )
        response.raise_for_status()
        payload = response.json()
        raw = "".join(part.get("text", "") for part in payload["candidates"][0]["content"]["parts"])
        result = json.loads(raw)
        action = result.get("action")
        if action == "digest":
            parsed_date = date.fromisoformat(result.get("date", ""))
            if parsed_date > today:
                return "unknown", None
            return action, parsed_date
        if action in {"help", "unknown"}:
            return action, None
    except (requests.RequestException, ValueError, KeyError, IndexError, TypeError) as exc:
        raise AIUnavailable("I couldn't understand that date. Try /today, /yesterday, or /digest YYYY-MM-DD.") from exc
    return "unknown", None


def _resolve_request(text: str, today: date, last_date: date | None) -> tuple[str, date | None]:
    normalized = " ".join(text.casefold().strip().split())
    if not normalized:
        return "unknown", None
    if normalized.startswith("/start") or normalized.startswith("/help") or normalized in {
        "help", "what can you do", "instructions", "commands",
    }:
        return "help", None
    if normalized in {"/today", "today", "today's digest", "todays digest"}:
        return "digest", today
    if normalized in {"/yesterday", "yesterday", "yesterday's digest", "yesterdays digest"}:
        return "digest", today - timedelta(days=1)
    if normalized in {"/last", "again", "same date", "repeat that"}:
        return ("digest", last_date) if last_date else ("digest", today)
    if normalized in {"day before yesterday", "two days ago", "the day before yesterday"}:
        return "digest", today - timedelta(days=2)
    if any(phrase in normalized for phrase in ("before that", "before day", "previous day", "day before that", "day before")):
        return "digest", (last_date or today) - timedelta(days=1)
    if any(phrase in normalized for phrase in ("day after that", "day after", "next day after that")):
        return "digest", (last_date or today) + timedelta(days=1)
    if normalized.startswith("/digest"):
        argument = normalized[len("/digest"):].strip()
        if not argument or argument == "today":
            return "digest", today
        if argument == "yesterday":
            return "digest", today - timedelta(days=1)
        explicit = _parse_explicit_date(argument, today)
        if explicit:
            return "digest", explicit
    explicit = _parse_explicit_date(normalized, today)
    if explicit:
        return "digest", explicit
    if "yesterday" in normalized:
        return "digest", today - timedelta(days=1)
    if "today" in normalized or "now" == normalized:
        return "digest", today
    return _interpret_with_gemini(text, today, last_date)


def _account_and_timezone() -> tuple[GoogleAccount | None, str]:
    accounts = list(db.session.scalars(select(GoogleAccount).order_by(GoogleAccount.connected_at.desc()).limit(2)))
    if len(accounts) != 1:
        return None, "Asia/Kolkata"
    account = accounts[0]
    schedule = db.session.get(TelegramDigestSchedule, account.google_sub)
    timezone_name = schedule.timezone if schedule else "Asia/Kolkata"
    return account, timezone_name


def _handle_message(text: str, state: TelegramBotState) -> None:
    account, timezone_name = _account_and_timezone()
    try:
        local_today = datetime.now(ZoneInfo(timezone_name)).date()
    except Exception:
        timezone_name = "Asia/Kolkata"
        local_today = datetime.now(ZoneInfo(timezone_name)).date()

    email_query = _email_subject_query(text)
    if email_query is not None:
        if not account:
            send_telegram_message("Connect exactly one Gmail account in MailMind before searching your email.")
            return
        _send_email_details(email_query, account)
        return

    action, target_date = _resolve_request(text, local_today, state.last_requested_date)
    if action == "help":
        send_telegram_message(_help_message(timezone_name))
        return
    if action != "digest" or target_date is None:
        send_telegram_message("I can send Gmail digests or look up an email by subject. Try /help for examples.")
        return
    if target_date > local_today:
        send_telegram_message("That date is in the future. Ask for today, a past date, or use /help.")
        return
    if not account:
        send_telegram_message("Connect exactly one Gmail account in the main MailMind app first, then ask me again.")
        return

    digest, selected_count, analyzed_count, total_count = _create_daily_digest(
        account, target_date, timezone_name
    )
    send_telegram_message(digest)
    record_manual_digest_delivery(
        account, target_date, selected_count, analyzed_count, total_count
    )
    state.last_requested_date = target_date
    state.updated_at = utc_now()
    db.session.commit()


def process_telegram_updates(long_poll_timeout: int = 5) -> int:
    """Poll Telegram long-polling updates for the configured private chat."""
    try:
        token, chat_id = _telegram_config()
    except TelegramConfigurationError:
        return 0

    state = db.session.get(TelegramBotState, chat_id)
    if state is None:
        state = TelegramBotState(chat_id=chat_id)
        db.session.add(state)
        db.session.commit()

    params: dict[str, Any] = {
        "timeout": long_poll_timeout,
        "limit": 100,
        "allowed_updates": json.dumps(["message"]),
    }
    if state.last_update_id is not None:
        params["offset"] = state.last_update_id + 1
    try:
        response = requests.get(
            f"https://api.telegram.org/bot{token}/getUpdates",
            params=params,
            timeout=(5, long_poll_timeout + 10),
        )
        payload = response.json()
    except (requests.RequestException, ValueError):
        current_app.logger.warning("Telegram bot update polling failed.")
        return 0
    if not response.ok or not isinstance(payload, dict) or not payload.get("ok"):
        # Never log Telegram's request URL because it contains the bot token.
        current_app.logger.warning("Telegram bot update polling was rejected (HTTP %s).", response.status_code)
        return 0

    processed = 0
    for update in payload.get("result", []):
        update_id = update.get("update_id")
        if not isinstance(update_id, int):
            continue
        message = update.get("message") or {}
        chat = message.get("chat") or {}
        try:
            if str(chat.get("id", "")) == chat_id:
                text = message.get("text")
                if isinstance(text, str):
                    _handle_message(text, state)
                else:
                    send_telegram_message("Please send a text request. Try /help for examples.")
        except (AIUnavailable, ReauthorizationRequired, TelegramDeliveryError, OSError, ValueError) as exc:
            current_app.logger.warning("Telegram bot request failed: %s", type(exc).__name__)
            try:
                send_telegram_message(
                    "I couldn't complete that request. Check Telegram and Gmail settings, then try /help."
                )
            except TelegramDeliveryError:
                pass
        except Exception as exc:
            db.session.rollback()
            current_app.logger.exception("Telegram bot request failed: %s", type(exc).__name__)
        state.last_update_id = update_id
        state.updated_at = utc_now()
        db.session.commit()
        processed += 1
    return processed
