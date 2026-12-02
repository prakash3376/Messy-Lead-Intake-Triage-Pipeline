"""Store reviewer edits and decisions separately from original intake responses."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision = "0005"
down_revision = "0004"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "lead_reviews",
        sa.Column("lead_id", sa.Uuid(), sa.ForeignKey("intake_records.id", ondelete="CASCADE"), primary_key=True),
        sa.Column("status", sa.String(16), nullable=False),
        sa.Column("extracted", JSONB(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.CheckConstraint("status IN ('NEEDS_REVIEW', 'APPROVED', 'REJECTED')", name="ck_lead_reviews_status"),
    )


def downgrade() -> None:
    op.drop_table("lead_reviews")
