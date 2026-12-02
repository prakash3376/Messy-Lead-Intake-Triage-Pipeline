import sqlalchemy as sa

from .intake_tables import metadata

csv_batches = sa.Table(
    "csv_batches",
    metadata,
    sa.Column("id", sa.Uuid(), primary_key=True),
    sa.Column("warning", sa.Text()),
    sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
)

csv_batch_rows = sa.Table(
    "csv_batch_rows",
    metadata,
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
    sa.Index("ix_csv_batch_rows_queue", "status", "available_at"),
)
