"""0001：交接单、outbox、CRM 尝试流水、站内通知。

Revision ID: 0001_handover
Revises:
Create Date: 2026-12-06
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0001_handover"
down_revision = None
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "sales_handovers",
        sa.Column("id", sa.Uuid(), primary_key=True, nullable=False),
        sa.Column("org_id", sa.String(64), nullable=False),
        sa.Column("site_id", sa.String(64), nullable=False),
        sa.Column("contract_id", sa.String(64), nullable=False),
        sa.Column("contract_no", sa.String(64), nullable=True),
        sa.Column("company_name", sa.String(200), nullable=True),
        sa.Column("status", sa.String(32), nullable=False, server_default="pending_claim"),
        sa.Column("package", sa.JSON(), nullable=False),
        sa.Column("missing_fields", sa.JSON(), nullable=False),
        sa.Column("signed_by_advisor_id", sa.String(64), nullable=False),
        sa.Column("assigned_manager_id", sa.String(64), nullable=True),
        sa.Column("assigned_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("assigned_by", sa.String(64), nullable=True),
        sa.Column("claimed_by", sa.String(64), nullable=True),
        sa.Column("claimed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("returned_by", sa.String(64), nullable=True),
        sa.Column("returned_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("returned_reason", sa.Text(), nullable=True),
        sa.Column("return_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("crm_sync_status", sa.String(16), nullable=False, server_default="pending"),
        sa.Column("crm_enterprise_ref", sa.String(64), nullable=True),
        sa.Column("crm_synced_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("plan_move_in_date", sa.Date(), nullable=True),
        sa.Column("version", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("created_by", sa.String(64), nullable=False, server_default="system"),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_by", sa.String(64), nullable=False, server_default="system"),
        sa.Column("deleted_at", sa.DateTime(timezone=True), nullable=True),
        sa.UniqueConstraint("org_id", "contract_id", name="uq_sales_handovers_org_contract"),
    )
    op.create_index("ix_sales_handovers_scope", "sales_handovers", ["org_id", "site_id", "status"])
    op.create_index("ix_sales_handovers_advisor", "sales_handovers", ["org_id", "signed_by_advisor_id"])
    op.create_index("ix_sales_handovers_manager", "sales_handovers", ["org_id", "assigned_manager_id"])

    op.create_table(
        "handover_outbox",
        sa.Column("id", sa.Uuid(), primary_key=True, nullable=False),
        sa.Column("org_id", sa.String(64), nullable=False),
        sa.Column("site_id", sa.String(64), nullable=False),
        sa.Column(
            "handover_id",
            sa.Uuid(),
            sa.ForeignKey("sales_handovers.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("event_type", sa.String(32), nullable=False, server_default="crm_upsert"),
        sa.Column("status", sa.String(16), nullable=False, server_default="pending"),
        sa.Column("attempts", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("next_attempt_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("last_error", sa.Text(), nullable=True),
        sa.Column("payload", sa.JSON(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.UniqueConstraint("handover_id", "event_type", name="uq_handover_outbox_event"),
    )
    op.create_index("ix_handover_outbox_due", "handover_outbox", ["status", "next_attempt_at"])

    op.create_table(
        "crm_sync_attempts",
        sa.Column("id", sa.Uuid(), primary_key=True, nullable=False),
        sa.Column(
            "outbox_id", sa.Uuid(), sa.ForeignKey("handover_outbox.id", ondelete="CASCADE"), nullable=False
        ),
        sa.Column("handover_id", sa.Uuid(), nullable=False),
        sa.Column("attempt_no", sa.Integer(), nullable=False),
        sa.Column("ok", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("error", sa.Text(), nullable=True),
        sa.Column("attempted_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.UniqueConstraint("outbox_id", "attempt_no", name="uq_crm_sync_attempt_no"),
    )
    op.create_index("ix_crm_sync_attempts_handover", "crm_sync_attempts", ["handover_id", "attempt_no"])

    op.create_table(
        "notifications",
        sa.Column("id", sa.Uuid(), primary_key=True, nullable=False),
        sa.Column("org_id", sa.String(64), nullable=False),
        sa.Column("site_id", sa.String(64), nullable=False),
        sa.Column("handover_id", sa.Uuid(), nullable=True),
        sa.Column("kind", sa.String(48), nullable=False),
        sa.Column("recipient_role", sa.String(32), nullable=False),
        sa.Column("recipient_id", sa.String(64), nullable=True),
        sa.Column("payload", sa.JSON(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("delivered_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.create_index("ix_notifications_recipient", "notifications", ["recipient_id", "created_at"])


def downgrade() -> None:
    op.drop_index("ix_notifications_recipient", table_name="notifications")
    op.drop_table("notifications")
    op.drop_index("ix_crm_sync_attempts_handover", table_name="crm_sync_attempts")
    op.drop_table("crm_sync_attempts")
    op.drop_index("ix_handover_outbox_due", table_name="handover_outbox")
    op.drop_table("handover_outbox")
    op.drop_index("ix_sales_handovers_manager", table_name="sales_handovers")
    op.drop_index("ix_sales_handovers_advisor", table_name="sales_handovers")
    op.drop_index("ix_sales_handovers_scope", table_name="sales_handovers")
    op.drop_table("sales_handovers")
