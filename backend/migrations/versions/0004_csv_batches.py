"""Persist CSV batches, durable row claims, and a shared provider rate limit."""

import sqlalchemy as sa
from alembic import op

revision = "0004"
down_revision = "0003"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "provider_rate_limits",
        sa.Column("provider", sa.String(32), primary_key=True),
        sa.Column("next_start_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_table(
        "csv_batches",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("warning", sa.Text()),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
    )
    op.create_table(
        "csv_batch_rows",
        sa.Column("batch_id", sa.Uuid(), sa.ForeignKey("csv_batches.id", ondelete="CASCADE"), primary_key=True),
        sa.Column("row_number", sa.Integer(), primary_key=True),
        sa.Column("raw_text", sa.Text()),
        sa.Column("source", sa.String(16)),
        sa.Column("external_id", sa.String(255)),
        sa.Column("status", sa.String(16), nullable=False),
        sa.Column("error", sa.Text()),
        sa.Column("lead_id", sa.Uuid(), sa.ForeignKey("intake_records.id", ondelete="SET NULL")),
        sa.Column("routing_status", sa.String(16)),
        sa.Column("claim_token", sa.Uuid()),
        sa.Column("available_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.CheckConstraint(
            "status IN ('QUEUED', 'PROCESSING', 'COMPLETED', 'INVALID', 'FAILED')", name="ck_csv_batch_rows_status",
        ),
    )
    op.create_index("ix_csv_batch_rows_queue", "csv_batch_rows", ["status", "available_at"])


def downgrade() -> None:
    op.drop_table("csv_batch_rows")
    op.drop_table("csv_batches")
    op.drop_table("provider_rate_limits")
