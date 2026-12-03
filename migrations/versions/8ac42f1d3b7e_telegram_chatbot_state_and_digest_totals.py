"""add digest totals and Telegram bot conversation state

Revision ID: 8ac42f1d3b7e
Revises: f13c92a7b6d4
Create Date: 2026-12-03
"""

from alembic import op
import sqlalchemy as sa


revision = "8ac42f1d3b7e"
down_revision = "f13c92a7b6d4"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column(
        "telegram_digest_delivery",
        sa.Column("total_count", sa.Integer(), nullable=False, server_default="0"),
    )
    op.create_table(
        "telegram_bot_state",
        sa.Column("chat_id", sa.String(length=64), nullable=False),
        sa.Column("last_update_id", sa.BigInteger(), nullable=True),
        sa.Column("last_requested_date", sa.Date(), nullable=True),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("chat_id"),
    )


def downgrade():
    op.drop_table("telegram_bot_state")
    op.drop_column("telegram_digest_delivery", "total_count")
