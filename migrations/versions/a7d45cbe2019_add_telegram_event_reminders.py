"""add one-time Telegram event reminders

Revision ID: a7d45cbe2019
Revises: 8ac42f1d3b7e
Create Date: 2026-12-03 00:00:00.000000
"""

from alembic import op
import sqlalchemy as sa


revision = "a7d45cbe2019"
down_revision = "8ac42f1d3b7e"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "telegram_event_reminder",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("google_sub", sa.String(length=255), nullable=False),
        sa.Column("title", sa.String(length=200), nullable=False),
        sa.Column("event_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("timezone", sa.String(length=64), nullable=False),
        sa.Column("joining_url", sa.Text(), nullable=False),
        sa.Column("status", sa.String(length=16), nullable=False),
        sa.Column("sent_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(
            ["google_sub"], ["google_account.google_sub"], ondelete="CASCADE"
        ),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "ix_telegram_event_reminder_google_sub",
        "telegram_event_reminder",
        ["google_sub"],
    )
    op.create_index(
        "ix_telegram_event_reminder_event_at",
        "telegram_event_reminder",
        ["event_at"],
    )
    op.create_index(
        "ix_telegram_event_reminder_status",
        "telegram_event_reminder",
        ["status"],
    )


def downgrade():
    op.drop_index("ix_telegram_event_reminder_status", table_name="telegram_event_reminder")
    op.drop_index("ix_telegram_event_reminder_event_at", table_name="telegram_event_reminder")
    op.drop_index("ix_telegram_event_reminder_google_sub", table_name="telegram_event_reminder")
    op.drop_table("telegram_event_reminder")
