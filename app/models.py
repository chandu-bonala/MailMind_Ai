"""Database models used by the Gmail connection flow."""

from datetime import datetime, timezone

from .extensions import db


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


class GoogleAccount(db.Model):
    """A connected Google identity and its encrypted OAuth credentials."""

    google_sub = db.Column(db.String(255), primary_key=True)
    email = db.Column(db.String(320), nullable=False, index=True)
    encrypted_credentials = db.Column(db.Text, nullable=False)
    connected_at = db.Column(db.DateTime(timezone=True), nullable=False, default=utc_now)
    last_synced_at = db.Column(db.DateTime(timezone=True), nullable=True)
    emails = db.relationship(
        "ProcessedEmail",
        back_populates="account",
        cascade="all, delete-orphan",
    )
    telegram_schedule = db.relationship(
        "TelegramDigestSchedule", back_populates="account", cascade="all, delete-orphan",
        uselist=False,
    )
    telegram_deliveries = db.relationship(
        "TelegramDigestDelivery", back_populates="account", cascade="all, delete-orphan",
    )


class ProcessedEmail(db.Model):
    """A normalized Gmail message retained for later analysis and retrieval."""

    __tablename__ = "processed_email"
    __table_args__ = (
        db.Index("ix_processed_email_account_received", "google_sub", "received_at"),
    )

    google_sub = db.Column(
        db.String(255),
        db.ForeignKey("google_account.google_sub", ondelete="CASCADE"),
        primary_key=True,
    )
    gmail_message_id = db.Column(db.String(255), primary_key=True)
    thread_id = db.Column(db.String(255), nullable=False, default="")
    rfc_message_id = db.Column(db.String(512), nullable=False, default="")
    sender = db.Column(db.Text, nullable=False, default="Unknown sender")
    recipient = db.Column(db.Text, nullable=False, default="")
    cc = db.Column(db.Text, nullable=False, default="")
    subject = db.Column(db.Text, nullable=False, default="(No subject)")
    raw_date = db.Column(db.Text, nullable=False, default="")
    received_at = db.Column(db.DateTime(timezone=True), nullable=True)
    snippet = db.Column(db.Text, nullable=False, default="")
    plain_text_body = db.Column(db.Text, nullable=False, default="")
    sanitized_html_body = db.Column(db.Text, nullable=False, default="")
    is_unread = db.Column(db.Boolean, nullable=False, default=False, index=True)
    labels = db.Column(db.JSON, nullable=False, default=list)
    attachments = db.Column(db.JSON, nullable=False, default=list)
    size_estimate = db.Column(db.Integer, nullable=False, default=0)
    content_hash = db.Column(db.String(64), nullable=False, index=True)
    synced_at = db.Column(db.DateTime(timezone=True), nullable=False, default=utc_now)
    ai_analysis = db.Column(db.JSON, nullable=True)
    ai_analyzed_at = db.Column(db.DateTime(timezone=True), nullable=True)

    account = db.relationship("GoogleAccount", back_populates="emails")


class TelegramDigestSchedule(db.Model):
    """One opt-in daily Telegram digest schedule for a connected mailbox."""

    __tablename__ = "telegram_digest_schedule"

    google_sub = db.Column(
        db.String(255), db.ForeignKey("google_account.google_sub", ondelete="CASCADE"),
        primary_key=True,
    )
    enabled = db.Column(db.Boolean, nullable=False, default=False)
    frequency = db.Column(db.String(16), nullable=False, default="daily")
    send_time = db.Column(db.String(5), nullable=False, default="07:00")
    timezone = db.Column(db.String(64), nullable=False, default="Asia/Kolkata")
    start_date = db.Column(db.Date, nullable=False)
    send_date = db.Column(db.Date, nullable=True)
    created_at = db.Column(db.DateTime(timezone=True), nullable=False, default=utc_now)
    updated_at = db.Column(db.DateTime(timezone=True), nullable=False, default=utc_now, onupdate=utc_now)
    account = db.relationship("GoogleAccount", back_populates="telegram_schedule")


class TelegramDigestDelivery(db.Model):
    """At-most-once daily delivery record for scheduler retries and history."""

    __tablename__ = "telegram_digest_delivery"
    __table_args__ = (
        db.UniqueConstraint("google_sub", "local_date", name="uq_telegram_digest_account_date"),
    )

    id = db.Column(db.Integer, primary_key=True)
    google_sub = db.Column(
        db.String(255), db.ForeignKey("google_account.google_sub", ondelete="CASCADE"),
        nullable=False, index=True,
    )
    local_date = db.Column(db.Date, nullable=False)
    status = db.Column(db.String(20), nullable=False, default="sending")
    message_count = db.Column(db.Integer, nullable=False, default=0)
    analyzed_count = db.Column(db.Integer, nullable=False, default=0)
    total_count = db.Column(db.Integer, nullable=False, default=0)
    attempt_count = db.Column(db.Integer, nullable=False, default=0)
    attempted_at = db.Column(db.DateTime(timezone=True), nullable=False, default=utc_now)
    completed_at = db.Column(db.DateTime(timezone=True), nullable=True)
    account = db.relationship("GoogleAccount", back_populates="telegram_deliveries")


class TelegramBotState(db.Model):
    """Polling offset and date context for the configured private Telegram bot."""

    __tablename__ = "telegram_bot_state"

    chat_id = db.Column(db.String(64), primary_key=True)
    last_update_id = db.Column(db.BigInteger, nullable=True)
    last_requested_date = db.Column(db.Date, nullable=True)
    updated_at = db.Column(db.DateTime(timezone=True), nullable=False, default=utc_now, onupdate=utc_now)


class TelegramEventReminder(db.Model):
    """One-time event reminder delivered to the configured private Telegram chat."""

    __tablename__ = "telegram_event_reminder"

    id = db.Column(db.Integer, primary_key=True)
    google_sub = db.Column(
        db.String(255), db.ForeignKey("google_account.google_sub", ondelete="CASCADE"),
        nullable=False, index=True,
    )
    title = db.Column(db.String(200), nullable=False)
    event_at = db.Column(db.DateTime(timezone=True), nullable=False, index=True)
    timezone = db.Column(db.String(64), nullable=False, default="Asia/Kolkata")
    joining_url = db.Column(db.Text, nullable=False)
    status = db.Column(db.String(16), nullable=False, default="pending", index=True)
    sent_at = db.Column(db.DateTime(timezone=True), nullable=True)
    created_at = db.Column(db.DateTime(timezone=True), nullable=False, default=utc_now)

