"""bound scheduled digest retry attempts

Revision ID: f13c92a7b6d4
Revises: d130be41f8a7
Create Date: 2026-12-03
"""

from alembic import op
import sqlalchemy as sa


revision = "f13c92a7b6d4"
down_revision = "d130be41f8a7"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column(
        "telegram_digest_delivery",
        sa.Column("attempt_count", sa.Integer(), nullable=False, server_default="0"),
    )


def downgrade():
    op.drop_column("telegram_digest_delivery", "attempt_count")
