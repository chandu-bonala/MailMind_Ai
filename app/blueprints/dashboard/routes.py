from flask import current_app, flash, jsonify, redirect, render_template, request, url_for
from collections import Counter
from datetime import date, datetime, timedelta, timezone
import re
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError
from google.auth.exceptions import GoogleAuthError
from googleapiclient.errors import Error as GoogleApiError, HttpError
from requests import RequestException

from ...extensions import db
from ...models import ProcessedEmail, TelegramDigestDelivery, TelegramDigestSchedule, utc_now
from ...services.ai_service import AIUnavailable, ask_gemini
from ...services.email_sync import sync_recent_emails
from ...services.google_oauth import ReauthorizationRequired, load_credentials
from ...services.telegram_digest import (
    TelegramConfigurationError,
    TelegramDeliveryError,
    record_manual_digest_delivery,
    send_digest_now,
    send_test_message,
)
from ..auth.routes import current_account
from . import dashboard_bp


def _refresh_messages(account):
    credentials = load_credentials(account)
    gmail_email, messages = sync_recent_emails(
        account, credentials, current_app.config["MAILMIND_MAX_EMAILS"]
    )
    if gmail_email and gmail_email.lower() != account.email.lower():
        raise ReauthorizationRequired("The connected Gmail identity changed.")
    account.last_synced_at = utc_now()
    db.session.commit()
    return messages


@dashboard_bp.get("/")
def index():
    account = current_account()
    messages = []
    sync_error = None
    if account:
        last_synced = account.last_synced_at
        if last_synced and last_synced.tzinfo is None:
            last_synced = last_synced.replace(tzinfo=timezone.utc)
        should_sync = not last_synced or (utc_now() - last_synced).total_seconds() > 600
        if should_sync:
            try:
                messages = _refresh_messages(account)
            except ReauthorizationRequired:
                db.session.rollback()
                sync_error = "Your Google session expired. Reconnect Gmail to continue."
                messages = _page_messages(account)
            except (GoogleAuthError, GoogleApiError, HttpError, OSError, RequestException, TypeError, ValueError):
                db.session.rollback()
                current_app.logger.exception("Gmail inbox fetch failed")
                sync_error = "We could not load your inbox. Try syncing again."
                messages = _page_messages(account)
        else:
            messages = _page_messages(account)
    selected_filter = request.args.get("filter", "all")
    if selected_filter == "unread":
        messages = [m for m in messages if m["unread"]]
    elif selected_filter == "attachments":
        messages = [m for m in messages if m["attachments"]]
    search_query = request.args.get("q", "").strip()[:160]
    if search_query:
        needle = search_query.casefold()
        messages = [m for m in messages if needle in " ".join((m["sender"], m["subject"], m["snippet"], m["plain_text"])).casefold()]
    return render_template(
        "dashboard.html",
        page_title="Overview",
        account=account,
        messages=messages,
        sync_error=sync_error,
        last_synced=account.last_synced_at if account else None,
        search_query=search_query,
    )


@dashboard_bp.post("/sync")
def sync_inbox():
    account = current_account()
    if not account:
        flash("Connect Gmail before syncing your inbox.", "warning")
    else:
        try:
            messages = _refresh_messages(account)
            flash(f"Synced {len(messages)} recent messages.", "success")
        except ReauthorizationRequired:
            db.session.rollback()
            flash("Your Google session expired. Reconnect Gmail to continue.", "warning")
        except (GoogleAuthError, GoogleApiError, HttpError, OSError, RequestException, TypeError, ValueError):
            db.session.rollback()
            current_app.logger.exception("Gmail inbox sync failed")
            flash("Inbox sync failed. Check the Gmail connection and try again.", "error")
    return redirect(url_for("dashboard.index"))


def _stored_messages(account):
    return list(db.session.scalars(
        db.select(ProcessedEmail)
        .where(ProcessedEmail.google_sub == account.google_sub)
        .order_by(ProcessedEmail.received_at.desc())
        .limit(current_app.config["MAILMIND_MAX_EMAILS"])
    ))


def _page_messages(account):
    records = _stored_messages(account) if account else []
    result = []
    for record in records:
        result.append({
            "id": record.gmail_message_id,
            "sender": record.sender,
            "subject": record.subject,
            "snippet": record.snippet or record.plain_text_body[:240],
            "plain_text": record.plain_text_body or "",
            "unread": record.is_unread,
            "labels": record.labels or [],
            "attachments": record.attachments or [],
            "date": record.raw_date,
            "received_at": record.received_at,
            "gmail_url": f"https://mail.google.com/mail/u/0/#all/{record.gmail_message_id}",
        })
    return result


def _message_page(title, eyebrow, description, messages, account):
    search_query = request.args.get("q", "").strip()[:160]
    if search_query:
        needle = search_query.casefold()
        messages = [m for m in messages if needle in " ".join((m["sender"], m["subject"], m["snippet"], m["plain_text"])).casefold()]
    return render_template("message_page.html", page_title=title, eyebrow=eyebrow,
                           description=description, messages=messages, account=account,
                           sync_error=None, search_query=search_query)


@dashboard_bp.get("/smart-inbox")
def smart_inbox():
    account = current_account()
    messages = _page_messages(account)
    selected_filter = request.args.get("filter", "all")
    if selected_filter == "unread":
        messages = [m for m in messages if m["unread"]]
    elif selected_filter == "attachments":
        messages = [m for m in messages if m["attachments"]]
    query = request.args.get("q", "").strip().casefold()
    if query:
        messages = [m for m in messages if query in " ".join((m["sender"], m["subject"], m["snippet"], m["plain_text"])).casefold()]
    return render_template("message_page.html", page_title="Smart inbox", eyebrow="YOUR MAIL, ORGANIZED",
                           description="Search your latest synced messages across sender, subject, and body.",
                           messages=messages, account=account, sync_error=None,
                           search_query=request.args.get("q", ""), selected_filter=selected_filter)


@dashboard_bp.get("/important")
def important():
    account = current_account()
    messages = [m for m in _page_messages(account) if {str(x).upper() for x in m["labels"]} & {"IMPORTANT", "STARRED"}]
    return _message_page("Important", "PRIORITY MAIL", "Messages Gmail marks important or starred.", messages, account)


@dashboard_bp.get("/follow-ups")
def follow_ups():
    account = current_account()
    indicators = re.compile(r"\b(reply|respond|follow[ -]?up|please send|please share|let me know|waiting for|action required|approval needed)\b", re.I)
    messages = [m for m in _page_messages(account) if indicators.search(m["subject"] + " " + m["plain_text"])]
    return _message_page("Follow-ups", "POSSIBLE NEXT STEPS", "Messages with wording that may need a reply or action. Review each message before acting.", messages, account)


@dashboard_bp.get("/deadlines")
def deadlines():
    account = current_account()
    markers = re.compile(r"\b(due|deadline|by (?:monday|tuesday|wednesday|thursday|friday|saturday|sunday|\d{1,2}|tomorrow|today|jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|jun(?:e)?|jul(?:y)?|aug(?:ust)?|sep(?:tember)?|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?)|before (?:monday|tuesday|wednesday|thursday|friday|saturday|sunday|\d{1,2}|tomorrow|today)|expires?|no later than)\b", re.I)
    messages = [m for m in _page_messages(account) if markers.search(m["subject"] + " " + m["plain_text"])]
    return _message_page("Deadlines", "DATES TO REVIEW", "Possible date-sensitive messages found in your recent synced inbox.", messages, account)


@dashboard_bp.get("/assistant")
def assistant():
    return render_template("assistant.html", page_title="AI assistant", account=current_account(), sync_error=None)


@dashboard_bp.post("/ai/briefing")
def ai_briefing():
    account = current_account()
    if not account:
        return jsonify(error="Connect Gmail first."), 401
    try:
        answer = ask_gemini(
            "Write a concise inbox briefing. Identify urgent or important messages, deadlines, and suggested next actions. Cite subjects; do not invent facts.",
            _stored_messages(account),
        )
        return jsonify(briefing=answer)
    except AIUnavailable as exc:
        return jsonify(error=str(exc)), 503


@dashboard_bp.post("/ai/chat")
def ai_chat():
    account = current_account()
    if not account:
        return jsonify(error="Connect Gmail first."), 401
    question = (request.get_json(silent=True) or {}).get("message", "")
    if not isinstance(question, str) or not question.strip():
        return jsonify(error="Enter a question about your inbox."), 400
    try:
        answer = ask_gemini(
            "Answer the user's question using only the provided inbox messages. Be concise, cite relevant subjects, and say when the inbox does not contain the answer.",
            _stored_messages(account), question.strip(),
        )
        return jsonify(answer=answer)
    except AIUnavailable as exc:
        return jsonify(error=str(exc)), 503


@dashboard_bp.get("/analytics")
def analytics():
    account = current_account()
    messages = _page_messages(account)
    sender_counts = Counter((m["sender"].split("<")[-1].strip("> ") or m["sender"]) for m in messages)
    today = utc_now().date()
    date_counts = Counter(m["received_at"].date() for m in messages if m["received_at"])
    chart_data = [((today - timedelta(days=offset)).strftime("%a"), date_counts[today - timedelta(days=offset)]) for offset in range(6, -1, -1)]
    top_senders = sender_counts.most_common(5)
    max_sender = max((count for _, count in top_senders), default=1)
    max_day = max((count for _, count in chart_data), default=1)
    return render_template("analytics.html", page_title="Analytics", account=account,
                           messages=messages, sync_error=None,
                           unread_count=sum(m["unread"] for m in messages),
                           attachment_count=sum(len(m["attachments"]) for m in messages),
                           top_senders=top_senders, max_sender=max_sender,
                           chart_data=chart_data, max_day=max_day,
                           important_count=sum(bool({str(x).upper() for x in m["labels"]} & {"IMPORTANT", "STARRED"}) for m in messages))


@dashboard_bp.get("/schedule")
def digest_schedule():
    account = current_account()
    schedule = db.session.get(TelegramDigestSchedule, account.google_sub) if account else None
    deliveries = []
    if account:
        deliveries = list(db.session.scalars(
            db.select(TelegramDigestDelivery)
            .where(TelegramDigestDelivery.google_sub == account.google_sub)
            .order_by(TelegramDigestDelivery.local_date.desc())
            .limit(7)
        ))
    zone_name = schedule.timezone if schedule else "Asia/Kolkata"
    try:
        today_local = datetime.now(ZoneInfo(zone_name)).date()
    except ZoneInfoNotFoundError:
        today_local = datetime.now(ZoneInfo("Asia/Kolkata")).date()
    return render_template("schedule.html", page_title="Daily digest", account=account,
                           schedule=schedule, deliveries=deliveries,
                           today_local=today_local,
                           telegram_ready=bool(current_app.config.get("TELEGRAM_BOT_TOKEN") and current_app.config.get("TELEGRAM_CHAT_ID")),
                           sync_error=None)


@dashboard_bp.post("/schedule")
def save_digest_schedule():
    account = current_account()
    if not account:
        flash("Connect Gmail before setting up a digest.", "warning")
        return redirect(url_for("dashboard.digest_schedule"))
    enabled = request.form.get("enabled") == "on"
    frequency = request.form.get("frequency", "daily")
    send_time = request.form.get("send_time", "07:00")
    timezone_name = request.form.get("timezone", "Asia/Kolkata").strip()
    if frequency not in {"daily", "weekdays", "once"}:
        flash("Choose Daily, Weekdays, or a specific date.", "error")
        return redirect(url_for("dashboard.digest_schedule"))
    try:
        scheduled_time = datetime.strptime(send_time, "%H:%M").time()
        zone = ZoneInfo(timezone_name)
    except (ValueError, ZoneInfoNotFoundError):
        flash("Enter a valid delivery time and time zone, such as Asia/Kolkata.", "error")
        return redirect(url_for("dashboard.digest_schedule"))
    if enabled and not (current_app.config.get("TELEGRAM_BOT_TOKEN") and current_app.config.get("TELEGRAM_CHAT_ID")):
        flash("Add TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_ID to the server environment first.", "error")
        return redirect(url_for("dashboard.digest_schedule"))

    now_local = datetime.now(zone)
    requested_date = None
    if frequency == "once":
        try:
            requested_date = date.fromisoformat(request.form.get("send_date", ""))
        except ValueError:
            flash("Choose a valid date for the one-time digest.", "error")
            return redirect(url_for("dashboard.digest_schedule"))
        if requested_date < now_local.date() or (requested_date == now_local.date() and now_local.time().replace(tzinfo=None) >= scheduled_time):
            flash("Choose a future date and time for a one-time digest.", "error")
            return redirect(url_for("dashboard.digest_schedule"))
        start_date = requested_date
    else:
        start_date = now_local.date() if now_local.time().replace(tzinfo=None) < scheduled_time else now_local.date() + timedelta(days=1)
    schedule = db.session.get(TelegramDigestSchedule, account.google_sub)
    if schedule is None:
        schedule = TelegramDigestSchedule(google_sub=account.google_sub, start_date=start_date)
        db.session.add(schedule)
    schedule.enabled = enabled
    schedule.frequency = frequency
    schedule.send_time = send_time
    schedule.timezone = timezone_name
    schedule.start_date = start_date
    schedule.send_date = requested_date
    schedule.updated_at = utc_now()
    db.session.commit()
    flash("Digest schedule saved. Gemini will analyze that day's inbox and select messages that need your attention.", "success")
    return redirect(url_for("dashboard.digest_schedule"))


@dashboard_bp.post("/schedule/send-now")
def send_digest_now_route():
    account = current_account()
    if not account:
        flash("Connect Gmail before sending a digest.", "warning")
        return redirect(url_for("dashboard.digest_schedule"))
    try:
        _, selected_count, analyzed_count = send_digest_now(account)
        schedule = db.session.get(TelegramDigestSchedule, account.google_sub)
        timezone_name = schedule.timezone if schedule else "Asia/Kolkata"
        local_day = datetime.now(ZoneInfo(timezone_name)).date()
        record_manual_digest_delivery(account, local_day, selected_count, analyzed_count)
        flash(
            f"Today's digest was sent now. Gemini reviewed {analyzed_count} messages and selected {selected_count}.",
            "success",
        )
    except (TelegramConfigurationError, TelegramDeliveryError, AIUnavailable) as exc:
        db.session.rollback()
        flash(str(exc), "error")
    except (ReauthorizationRequired, GoogleAuthError, GoogleApiError, HttpError,
            RequestException, OSError, ValueError, ZoneInfoNotFoundError):
        db.session.rollback()
        current_app.logger.exception("Immediate Telegram digest failed")
        flash("The digest could not be sent. Check Gmail, Gemini, and Telegram settings, then try again.", "error")
    return redirect(url_for("dashboard.digest_schedule"))


@dashboard_bp.post("/schedule/test")
def test_telegram_connection():
    if not current_account():
        flash("Connect Gmail before testing the digest setup.", "warning")
        return redirect(url_for("dashboard.digest_schedule"))
    try:
        send_test_message()
        flash("Test message sent to your Telegram chat.", "success")
    except (TelegramConfigurationError, TelegramDeliveryError) as exc:
        flash(str(exc), "error")
    return redirect(url_for("dashboard.digest_schedule"))
