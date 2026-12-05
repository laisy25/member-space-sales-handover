"""测试公用构件：角色头、交接单种子数据、库内断言辅助。

交接单由前置工单（合同签约）生成，本单不提供创建接口，所以测试直接写库，
与真实链路的差异只在「谁来 insert 第一行」，其余状态转换都走 HTTP 接口。
"""

from __future__ import annotations

import uuid
from datetime import datetime, timezone
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from handover.models import (
    STATUS_PENDING_CLAIM,
    CrmSyncAttempt,
    Handover,
    HandoverOutbox,
    Notification,
)
from handover.package import compute_missing_fields

ORG = "ORG-DEMO"
SITE_A = "SITE-A"
SITE_B = "SITE-B"
ADVISOR_A = "AD-A-001"
ADVISOR_A2 = "AD-A-002"
ADVISOR_B = "AD-B-001"
MM_A1 = "MM-A-001"
MM_A2 = "MM-A-002"
MM_A3 = "MM-A-003"
MM_B1 = "MM-B-001"

COMPLETE_PACKAGE: dict[str, str] = {
    "company_name": "示例智造（虚构）有限公司",
    "unified_social_credit_code": "91310000MA1FL0XX0X",
    "contact_name": "张三",
    "contact_phone": "13800000000",
    "contract_no": "HT-2026-0001",
    "plan_move_in_date": "2026-09-01",
}


def headers(user_id: str, role: str, *, site_id: str = SITE_A, org_id: str = ORG) -> dict[str, str]:
    return {
        "X-Org-Id": org_id,
        "X-Site-Id": site_id,
        "X-User-Id": user_id,
        "X-Role": role,
    }


def manager_headers(manager_id: str = MM_A1, *, site_id: str = SITE_A) -> dict[str, str]:
    return headers(manager_id, "member_manager", site_id=site_id)


def advisor_headers(advisor_id: str = ADVISOR_A) -> dict[str, str]:
    return headers(advisor_id, "advisor")


def lead_headers(*, site_id: str = SITE_A) -> dict[str, str]:
    return headers("SL-A-001", "site_lead", site_id=site_id)


def create_handover(
    session: Session,
    *,
    contract_id: str | None = None,
    package: dict[str, Any] | None = None,
    status: str = STATUS_PENDING_CLAIM,
    advisor_id: str = ADVISOR_A,
    site_id: str = SITE_A,
    org_id: str = ORG,
    assigned_manager_id: str | None = None,
    claimed_by: str | None = None,
    contract_no: str | None = None,
) -> Handover:
    pkg = dict(COMPLETE_PACKAGE if package is None else package)
    handover = Handover(
        org_id=org_id,
        site_id=site_id,
        contract_id=contract_id or f"CT-{uuid.uuid4().hex[:10]}",
        contract_no=contract_no or pkg.get("contract_no"),
        company_name=pkg.get("company_name"),
        status=status,
        package=pkg,
        missing_fields=compute_missing_fields(pkg),
        signed_by_advisor_id=advisor_id,
        assigned_manager_id=assigned_manager_id,
        claimed_by=claimed_by,
        claimed_at=datetime.now(timezone.utc) if claimed_by else None,
    )
    session.add(handover)
    session.commit()
    session.refresh(handover)
    return handover


def outbox_events(session: Session) -> list[HandoverOutbox]:
    return list(session.execute(select(HandoverOutbox)).scalars().all())


def attempts(session: Session) -> list[CrmSyncAttempt]:
    return list(
        session.execute(select(CrmSyncAttempt).order_by(CrmSyncAttempt.attempt_no)).scalars().all()
    )


def notifications(session: Session, kind: str | None = None) -> list[Notification]:
    rows = list(session.execute(select(Notification).order_by(Notification.created_at)).scalars().all())
    return [n for n in rows if kind is None or n.kind == kind]


def as_utc(value: datetime) -> datetime:
    """SQLite 读回来的时间可能是 naive，统一按 UTC 断言。"""
    return value if value.tzinfo else value.replace(tzinfo=timezone.utc)
