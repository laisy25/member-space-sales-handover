"""ORM 模型：交接单、outbox、CRM 同步尝试流水、站内通知。

约定（客户统一技术约定）：
- 业务表统一含 id(UUID)、org_id、site_id、created_at、created_by、updated_at、updated_by、deleted_at；
- 金额一律以「分」存整数（本单表内无金额字段，预留字段由合同工单承担）；
- 软删除：所有业务查询过滤 `deleted_at IS NULL`。
"""

from __future__ import annotations

import uuid
from datetime import date, datetime, timezone
from typing import Any

from sqlalchemy import (
    JSON,
    Boolean,
    Date,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    Uuid,
)
from sqlalchemy.orm import Mapped, mapped_column

from .db import Base

# 交接单状态机：pending_claim -> claimed（终态，交接完成）/ returned_for_info -> pending_claim
STATUS_PENDING_CLAIM = "pending_claim"
STATUS_CLAIMED = "claimed"
STATUS_RETURNED_FOR_INFO = "returned_for_info"
ALL_STATUSES = (STATUS_PENDING_CLAIM, STATUS_CLAIMED, STATUS_RETURNED_FOR_INFO)

# CRM 同步状态
CRM_PENDING = "pending"
CRM_SYNCED = "synced"
CRM_FAILED = "failed"


def new_uuid() -> uuid.UUID:
    return uuid.uuid4()


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


class TimestampMixin:
    org_id: Mapped[str] = mapped_column(String(64), nullable=False)
    site_id: Mapped[str] = mapped_column(String(64), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utcnow)
    created_by: Mapped[str] = mapped_column(String(64), nullable=False, default="system")
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow, onupdate=utcnow
    )
    updated_by: Mapped[str] = mapped_column(String(64), nullable=False, default="system")
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class Handover(TimestampMixin, Base):
    """一条「签约合同待交接给会员经理」的记录。

    `package` 是签约顾问提交的合同资料包（JSON），`missing_fields` 由服务端按
    REQUIRED_FIELDS 重新计算后落库，前端只读展示、不信任前端传值。
    """

    __tablename__ = "sales_handovers"
    __table_args__ = (
        UniqueConstraint("org_id", "contract_id", name="uq_sales_handovers_org_contract"),
        Index("ix_sales_handovers_scope", "org_id", "site_id", "status"),
        Index("ix_sales_handovers_advisor", "org_id", "signed_by_advisor_id"),
        Index("ix_sales_handovers_manager", "org_id", "assigned_manager_id"),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=new_uuid)
    contract_id: Mapped[str] = mapped_column(String(64), nullable=False)
    contract_no: Mapped[str | None] = mapped_column(String(64), nullable=True)
    company_name: Mapped[str | None] = mapped_column(String(200), nullable=True)

    status: Mapped[str] = mapped_column(String(32), nullable=False, default=STATUS_PENDING_CLAIM)
    package: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False, default=dict)
    missing_fields: Mapped[list[str]] = mapped_column(JSON, nullable=False, default=list)

    signed_by_advisor_id: Mapped[str] = mapped_column(String(64), nullable=False)
    assigned_manager_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    assigned_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    assigned_by: Mapped[str | None] = mapped_column(String(64), nullable=True)

    claimed_by: Mapped[str | None] = mapped_column(String(64), nullable=True)
    claimed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    returned_by: Mapped[str | None] = mapped_column(String(64), nullable=True)
    returned_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    returned_reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    return_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)

    crm_sync_status: Mapped[str] = mapped_column(String(16), nullable=False, default=CRM_PENDING)
    crm_enterprise_ref: Mapped[str | None] = mapped_column(String(64), nullable=True)
    crm_synced_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    plan_move_in_date: Mapped[date | None] = mapped_column(Date, nullable=True)
    version: Mapped[int] = mapped_column(Integer, nullable=False, default=0)

    @property
    def is_visible_pending(self) -> bool:
        return self.status == STATUS_PENDING_CLAIM and self.deleted_at is None


class HandoverOutbox(Base):
    """事务性 outbox：领取成功与「待同步」事件在同一事务提交，CRM 失败重试不会丢事件。

    (handover_id, event_type) 唯一：同一交接单的领取 / 退回-再领取只保留一条同步事件，
    天然幂等；CRM 侧再以 contract_id 作为外部引用做二次幂等。
    """

    __tablename__ = "handover_outbox"
    __table_args__ = (
        UniqueConstraint("handover_id", "event_type", name="uq_handover_outbox_event"),
        Index("ix_handover_outbox_due", "status", "next_attempt_at"),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=new_uuid)
    org_id: Mapped[str] = mapped_column(String(64), nullable=False)
    site_id: Mapped[str] = mapped_column(String(64), nullable=False)
    handover_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("sales_handovers.id", ondelete="CASCADE"), nullable=False
    )
    event_type: Mapped[str] = mapped_column(String(32), nullable=False, default="crm_upsert")
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="pending")
    attempts: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    next_attempt_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow
    )
    last_error: Mapped[str | None] = mapped_column(Text, nullable=True)
    payload: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow, onupdate=utcnow
    )


class CrmSyncAttempt(Base):
    """每次真正打到 CRM 的尝试都留痕，退避曲线可被测试与运维直接核对。"""

    __tablename__ = "crm_sync_attempts"
    __table_args__ = (
        UniqueConstraint("outbox_id", "attempt_no", name="uq_crm_sync_attempt_no"),
        Index("ix_crm_sync_attempts_handover", "handover_id", "attempt_no"),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=new_uuid)
    outbox_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("handover_outbox.id", ondelete="CASCADE"), nullable=False
    )
    handover_id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    attempt_no: Mapped[int] = mapped_column(Integer, nullable=False)
    ok: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    attempted_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow
    )


class Notification(Base):
    """站内通知：通知签约顾问（被退回）/ 通知技术负责人（CRM 同步失败）。"""

    __tablename__ = "notifications"
    __table_args__ = (Index("ix_notifications_recipient", "recipient_id", "created_at"),)

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=new_uuid)
    org_id: Mapped[str] = mapped_column(String(64), nullable=False)
    site_id: Mapped[str] = mapped_column(String(64), nullable=False)
    handover_id: Mapped[uuid.UUID | None] = mapped_column(Uuid(as_uuid=True), nullable=True)
    kind: Mapped[str] = mapped_column(String(48), nullable=False)
    recipient_role: Mapped[str] = mapped_column(String(32), nullable=False)
    recipient_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    payload: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utcnow)
    delivered_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
