import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB

metadata = sa.MetaData()

intake_records = sa.Table(
    "intake_records",
    metadata,
    sa.Column("id", sa.Uuid(), primary_key=True),
    sa.Column("raw_text", sa.Text(), nullable=False),
    sa.Column("source", sa.String(16), nullable=False),
    sa.Column("external_id", sa.String(255)),
    sa.Column("fingerprint", sa.String(64), nullable=False),
    sa.Column("processing_state", sa.String(16), nullable=False, server_default="PENDING"),
    sa.Column("processing_token", sa.Uuid()),
    sa.Column("response_status", sa.SmallInteger()),
    sa.Column("response_body", JSONB(none_as_null=True)),
    sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
    sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now(), onupdate=sa.func.now()),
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

intake_audit_events = sa.Table(
    "intake_audit_events",
    metadata,
    sa.Column("id", sa.BigInteger(), sa.Identity(), primary_key=True),
    sa.Column("lead_id", sa.Uuid(), sa.ForeignKey("intake_records.id", ondelete="CASCADE"), nullable=False),
    sa.Column("event_type", sa.String(32), nullable=False),
    sa.Column("details", JSONB(none_as_null=True)),
    sa.Column("source", sa.String(16), nullable=False),
    sa.Column("external_id", sa.String(255)),
    sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
    sa.Index("ix_intake_audit_events_lead_id_id", "lead_id", "id"),
)

provider_rate_limits = sa.Table(
    "provider_rate_limits",
    metadata,
    sa.Column("provider", sa.String(32), primary_key=True),
    sa.Column("next_start_at", sa.DateTime(timezone=True), nullable=False),
)
