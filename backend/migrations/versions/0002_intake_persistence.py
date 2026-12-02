"""Store intake records and their audit events."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision = "0002"
down_revision = "0001"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "intake_records",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("raw_text", sa.Text(), nullable=False),
        sa.Column("source", sa.String(16), nullable=False),
        sa.Column("external_id", sa.String(255)),
        sa.Column("fingerprint", sa.String(64), nullable=False),
        sa.Column("processing_state", sa.String(16), nullable=False, server_default="PENDING"),
        sa.Column("response_status", sa.SmallInteger()),
        sa.Column("response_body", JSONB(none_as_null=True)),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.UniqueConstraint("fingerprint", name="uq_intake_records_fingerprint"),
        sa.CheckConstraint(
            "processing_state IN ('PENDING', 'PROCESSING', 'COMPLETED')",
            name="ck_intake_records_processing_state",
        ),
        sa.CheckConstraint(
            "(processing_state = 'COMPLETED' AND response_status IS NOT NULL "
            "AND response_status IN (200, 201) AND response_body IS NOT NULL "
            "AND jsonb_typeof(response_body) = 'object') OR "
            "(processing_state <> 'COMPLETED' AND response_status IS NULL AND response_body IS NULL)",
            name="ck_intake_records_complete_response",
        ),
    )
    op.create_table(
        "intake_audit_events",
        sa.Column("id", sa.BigInteger(), sa.Identity(), primary_key=True),
        sa.Column("lead_id", sa.Uuid(), sa.ForeignKey("intake_records.id", ondelete="CASCADE"), nullable=False),
        sa.Column("event_type", sa.String(32), nullable=False),
        sa.Column("source", sa.String(16), nullable=False),
        sa.Column("external_id", sa.String(255)),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
    )
    op.create_index("ix_intake_audit_events_lead_id_id", "intake_audit_events", ["lead_id", "id"])


def downgrade() -> None:
    op.drop_table("intake_audit_events")
    op.drop_table("intake_records")
