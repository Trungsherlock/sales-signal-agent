"""Persist review delivery results.

Revision ID: 0002
Revises: 0001
"""

import sqlalchemy as sa
from alembic import op

revision = "0002"
down_revision = "0001"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("recommendations", sa.Column("slack_delivery_error", sa.Text(), nullable=True))
    op.add_column(
        "reviews", sa.Column("hubspot_synced_at", sa.DateTime(timezone=True), nullable=True)
    )
    op.add_column("reviews", sa.Column("hubspot_error", sa.Text(), nullable=True))
    op.add_column("reviews", sa.Column("slack_error", sa.Text(), nullable=True))


def downgrade():
    for name in ("slack_error", "hubspot_error", "hubspot_synced_at"):
        op.drop_column("reviews", name)
    op.drop_column("recommendations", "slack_delivery_error")
