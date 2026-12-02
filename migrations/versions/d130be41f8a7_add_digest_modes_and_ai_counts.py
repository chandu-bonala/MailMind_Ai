"""add digest frequency/date and analyzed message counts

Revision ID: d130be41f8a7
Revises: c54e091d9e12
Create Date: 2026-12-02
"""

from alembic import op
import sqlalchemy as sa


revision = "d130be41f8a7"
down_revision = "c54e091d9e12"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("telegram_digest_schedule", sa.Column("frequency", sa.String(16), nullable=False, server_default="daily"))
    op.add_column("telegram_digest_schedule", sa.Column("send_date", sa.Date(), nullable=True))
    op.add_column("telegram_digest_delivery", sa.Column("analyzed_count", sa.Integer(), nullable=False, server_default="0"))


def downgrade():
    op.drop_column("telegram_digest_delivery", "analyzed_count")
    op.drop_column("telegram_digest_schedule", "send_date")
    op.drop_column("telegram_digest_schedule", "frequency")
