"""Persist the outbound webhook destination and delivery queue."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision = "0006"
down_revision = "0005"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "webhook_settings",
        sa.Column("id", sa.SmallInteger(), primary_key=True, autoincrement=False),
        sa.Column("destination", sa.Text()),
        sa.CheckConstraint("id = 1", name="ck_webhook_settings_singleton"),
    )
    op.create_table(
        "webhook_deliveries",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("lead_id", sa.Uuid(), sa.ForeignKey("intake_records.id", ondelete="CASCADE"), nullable=False),
        sa.Column("transition", sa.String(16), nullable=False),
        sa.Column("status", sa.String(16), nullable=False),
        sa.Column("destination", sa.Text()),
        sa.Column("payload", JSONB(), nullable=False),
        sa.Column("attempt_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("last_attempt_at", sa.DateTime(timezone=True)),
        sa.Column("finished_at", sa.DateTime(timezone=True)),
        sa.Column("http_status", sa.SmallInteger()),
        sa.Column("error", sa.Text()),
        sa.Column("claim_token", sa.Uuid()),
        sa.Column("claim_expires_at", sa.DateTime(timezone=True)),
        sa.UniqueConstraint("lead_id", "transition", name="uq_webhook_deliveries_transition"),
        sa.CheckConstraint("transition IN ('APPROVED', 'AUTO_QUALIFIED')", name="ck_webhook_deliveries_transition"),
        sa.CheckConstraint(
            "status IN ('QUEUED', 'SENDING', 'DELIVERED', 'FAILED', 'NOT_CONFIGURED')", name="ck_webhook_deliveries_status",
        ),
        sa.CheckConstraint("(destination IS NULL) = (status = 'NOT_CONFIGURED')", name="ck_webhook_deliveries_destination"),
    )
    op.create_index("ix_webhook_deliveries_queue", "webhook_deliveries", ["status", "created_at"])


def downgrade() -> None:
    op.drop_table("webhook_deliveries")
    op.drop_table("webhook_settings")
