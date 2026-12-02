"""Add pipeline audit details and processing claim tokens."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision = "0003"
down_revision = "0002"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("intake_records", sa.Column("processing_token", sa.Uuid()))
    op.add_column("intake_audit_events", sa.Column("details", JSONB(none_as_null=True)))


def downgrade() -> None:
    op.drop_column("intake_audit_events", "details")
    op.drop_column("intake_records", "processing_token")
