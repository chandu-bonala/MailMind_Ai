"""add Telegram daily digest schedule and delivery log

Revision ID: c54e091d9e12
Revises: bb100531efdb
Create Date: 2026-12-02 00:00:00.000000
"""

from alembic import op
import sqlalchemy as sa


revision = "c54e091d9e12"
down_revision = "6e81ac9b7f24"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "telegram_digest_schedule",
        sa.Column("google_sub", sa.String(length=255), nullable=False),
        sa.Column("enabled", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("send_time", sa.String(length=5), nullable=False, server_default="07:00"),
        sa.Column("timezone", sa.String(length=64), nullable=False, server_default="Asia/Kolkata"),
        sa.Column("start_date", sa.Date(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["google_sub"], ["google_account.google_sub"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("google_sub"),
    )
    op.create_table(
        "telegram_digest_delivery",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("google_sub", sa.String(length=255), nullable=False),
        sa.Column("local_date", sa.Date(), nullable=False),
        sa.Column("status", sa.String(length=20), nullable=False, server_default="sending"),
        sa.Column("message_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("attempted_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("completed_at", sa.DateTime(timezone=True), nullable=True),
        sa.ForeignKeyConstraint(["google_sub"], ["google_account.google_sub"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("google_sub", "local_date", name="uq_telegram_digest_account_date"),
    )
    op.create_index("ix_telegram_digest_delivery_google_sub", "telegram_digest_delivery", ["google_sub"])


def downgrade():
    op.drop_index("ix_telegram_digest_delivery_google_sub", table_name="telegram_digest_delivery")
    op.drop_table("telegram_digest_delivery")
    op.drop_table("telegram_digest_schedule")
