"""add persistent email intelligence fields

Revision ID: 6e81ac9b7f24
Revises: bb100531efdb
Create Date: 2026-11-30 15:30:00.000000
"""

from alembic import op
import sqlalchemy as sa


revision = "6e81ac9b7f24"
down_revision = "bb100531efdb"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("processed_email", sa.Column("ai_analysis", sa.JSON(), nullable=True))
    op.add_column(
        "processed_email",
        sa.Column("ai_analyzed_at", sa.DateTime(timezone=True), nullable=True),
    )


def downgrade():
    op.drop_column("processed_email", "ai_analyzed_at")
    op.drop_column("processed_email", "ai_analysis")
