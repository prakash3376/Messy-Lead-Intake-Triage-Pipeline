import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB

from .intake_tables import metadata

lead_reviews = sa.Table(
    "lead_reviews", metadata,
    sa.Column("lead_id", sa.Uuid(), sa.ForeignKey("intake_records.id", ondelete="CASCADE"), primary_key=True),
    sa.Column("status", sa.String(16), nullable=False),
    sa.Column("extracted", JSONB(), nullable=False),
    sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now(), onupdate=sa.func.now()),
    sa.CheckConstraint("status IN ('NEEDS_REVIEW', 'APPROVED', 'REJECTED')", name="ck_lead_reviews_status"),
)
