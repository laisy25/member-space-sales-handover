"""交接单领域服务：状态机、数据范围、并发领取、outbox 事件。

一处约定：服务层只做 flush，不 commit —— 提交由 API 层（或 outbox 处理器）按事务边界决定，
这样「领取成功 + 写 outbox 事件」必然在同一个事务里，不会出现「已领取但没事件」。
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import date, datetime, timezone
from typing import Any

from sqlalchemy import func, or_, select, update
from sqlalchemy.orm import Session

from . import iam, package as pkg
from .errors import (
    AlreadyClaimed,
    AssignedToOther,
    Conflict,
    Forbidden,
    InvalidField,
    NotClaimable,
    NotFound,
    PackageNotEditable,
    ReturnReasonTooShort,
    UnknownManager,
)
from .models import (
    ALL_STATUSES,
    CRM_PENDING,
    STATUS_CLAIMED,
    STATUS_PENDING_CLAIM,
    STATUS_RETURNED_FOR_INFO,
    Handover,
    HandoverOutbox,
    Notification,
    utcnow,
)

EVENT_CRM_UPSERT = "crm_upsert"
RETURN_REASON_MIN_CHARS = 10
RETURN_REASON_MAX_CHARS = 500
DEFAULT_PAGE_SIZE = 50
MAX_PAGE_SIZE = 200


@dataclass(frozen=True)
class Page:
    items: list[Handover]
    total: int
    limit: int
    offset: int


def _now() -> datetime:
    return utcnow()


def _base_query():
    return select(Handover).where(Handover.deleted_at.is_(None))


def _scope_predicate(actor: iam.Actor):
    """数据范围（列表与详情共用同一谓词，避免「列表看不到、详情能打开」的越权缝隙）。"""
    if actor.role == iam.ROLE_SITE_LEAD:
        return (Handover.org_id == actor.org_id) & (Handover.site_id == actor.site_id)
    if actor.role == iam.ROLE_MEMBER_MANAGER:
        # 本会所全部「待领取」+ 本人已领取（含退回补充前的那一次领取记录）
        return (
            (Handover.org_id == actor.org_id)
            & (Handover.site_id == actor.site_id)
            & or_(
                Handover.status == STATUS_PENDING_CLAIM,
                Handover.claimed_by == actor.user_id,
            )
        )
    if actor.role == iam.ROLE_ADVISOR:
        # 顾问只看自己签约的
        return (Handover.org_id == actor.org_id) & (Handover.signed_by_advisor_id == actor.user_id)
    return None


def list_handovers(
    session: Session,
    actor: iam.Actor,
    *,
    status: str | None = None,
    limit: int = DEFAULT_PAGE_SIZE,
    offset: int = 0,
) -> Page:
    predicate = _scope_predicate(actor)
    if predicate is None:
        raise Forbidden("当前角色无权查看交接单列表", details={"role": actor.role})
    if status is not None and status not in ALL_STATUSES:
        raise InvalidField("不支持的 status 过滤值", details={"allowed": list(ALL_STATUSES)})
    limit = max(1, min(int(limit), MAX_PAGE_SIZE))
    offset = max(0, int(offset))

    conditions = [Handover.deleted_at.is_(None), predicate]
    if status:
        conditions.append(Handover.status == status)

    total = session.execute(select(func.count()).select_from(Handover).where(*conditions)).scalar_one()
    rows = session.execute(
        select(Handover)
        .where(*conditions)
        .order_by(Handover.created_at.desc(), Handover.id)
        .limit(limit)
        .offset(offset)
    ).scalars().all()
    return Page(items=list(rows), total=int(total), limit=limit, offset=offset)


def get_handover(session: Session, actor: iam.Actor, handover_id: uuid.UUID) -> Handover:
    predicate = _scope_predicate(actor)
    if predicate is None:
        raise Forbidden("当前角色无权查看交接单", details={"role": actor.role})
    row = session.execute(
        _base_query().where(Handover.id == handover_id, predicate)
    ).scalar_one_or_none()
    if row is None:
        # 越权与不存在统一 404：不向调用方泄露其他会所/其他顾问的合同存在性
        raise NotFound("交接单不存在或不在你的数据范围内", details={"handover_id": str(handover_id)})
    return row


def _load_locked(session: Session, handover_id: uuid.UUID) -> Handover | None:
    """行锁读取：并发领取时第二个事务会在这里等第一个提交，再读到最新状态。

    SQLite 不支持 SELECT ... FOR UPDATE（方言会丢弃该子句），
    因此真正的并发安全还叠了一层 CAS 更新（见 claim）。
    """
    return session.execute(
        select(Handover).where(Handover.id == handover_id).with_for_update()
    ).scalar_one_or_none()


def patch_package(
    session: Session,
    actor: iam.Actor,
    handover_id: uuid.UUID,
    patch: dict[str, Any],
) -> Handover:
    actor.require(iam.ROLE_ADVISOR)
    handover = _load_locked(session, handover_id)
    if handover is None or handover.deleted_at is not None:
        raise NotFound("交接单不存在", details={"handover_id": str(handover_id)})
    if handover.signed_by_advisor_id != actor.user_id:
        raise Forbidden("只有签约顾问可以补充该交接单的资料")
    if handover.status not in (STATUS_PENDING_CLAIM, STATUS_RETURNED_FOR_INFO):
        raise PackageNotEditable(
            "当前状态不允许补充资料",
            details={"status": handover.status, "editable_statuses": [STATUS_PENDING_CLAIM, STATUS_RETURNED_FOR_INFO]},
        )
    pkg.validate_patch(patch)

    merged = pkg.merge_package(handover.package or {}, patch)
    missing = pkg.compute_missing_fields(merged)
    now = _now()
    values: dict[str, Any] = {
        "package": merged,
        "missing_fields": missing,
        "updated_at": now,
        "updated_by": actor.user_id,
        "version": Handover.version + 1,
    }
    if not pkg.is_blank(merged.get("plan_move_in_date")):
        values["plan_move_in_date"] = date.fromisoformat(merged["plan_move_in_date"].strip())
    if "company_name" in merged:
        values["company_name"] = (merged.get("company_name") or None)
    if "contract_no" in merged:
        values["contract_no"] = (merged.get("contract_no") or None)

    # returned_for_info 补齐后自动回到 pending_claim（仍缺项则留在 returned_for_info）
    if handover.status == STATUS_RETURNED_FOR_INFO and not missing:
        values["status"] = STATUS_PENDING_CLAIM
        values["claimed_by"] = None
        session.add(
            Notification(
                org_id=handover.org_id,
                site_id=handover.site_id,
                handover_id=handover.id,
                kind="handover_replenished",
                recipient_role=iam.ROLE_MEMBER_MANAGER,
                recipient_id=handover.assigned_manager_id,
                payload={"contract_id": handover.contract_id, "missing_fields": []},
            )
        )

    result = session.execute(
        update(Handover)
        .where(
            Handover.id == handover_id,
            Handover.status.in_((STATUS_PENDING_CLAIM, STATUS_RETURNED_FOR_INFO)),
            Handover.deleted_at.is_(None),
        )
        .values(**values)
    )
    if result.rowcount != 1:
        raise Conflict("交接单状态已被其他人改变，请刷新后重试")
    session.flush()
    session.refresh(handover)
    return handover


def assign_manager(
    session: Session,
    actor: iam.Actor,
    handover_id: uuid.UUID,
    manager_id: str | None,
) -> Handover:
    actor.require(iam.ROLE_SITE_LEAD)
    handover = _load_locked(session, handover_id)
    if handover is None or handover.deleted_at is not None or handover.org_id != actor.org_id:
        raise NotFound("交接单不存在", details={"handover_id": str(handover_id)})
    if handover.site_id != actor.site_id:
        raise Forbidden("只能指定本会所的交接单")
    if handover.status == STATUS_CLAIMED:
        raise Conflict(
            "交接单已完成领取，不能再指定会员经理",
            details={"status": handover.status},
        )

    target: str | None = manager_id.strip() if isinstance(manager_id, str) else manager_id
    if target is not None:
        roster = iam.members_in_site(actor.org_id, actor.site_id)
        if target not in roster:
            raise UnknownManager(
                "目标会员经理不在本会所在职名册内",
                details={"manager_id": target, "site_id": actor.site_id},
            )

    now = _now()
    result = session.execute(
        update(Handover)
        .where(
            Handover.id == handover_id,
            Handover.status != STATUS_CLAIMED,
            Handover.deleted_at.is_(None),
        )
        .values(
            assigned_manager_id=target,
            assigned_at=now if target else None,
            assigned_by=actor.user_id if target else None,
            updated_at=now,
            updated_by=actor.user_id,
            version=Handover.version + 1,
        )
    )
    if result.rowcount != 1:
        raise Conflict("交接单状态已被其他人改变，请刷新后重试")
    if target:
        session.add(
            Notification(
                org_id=handover.org_id,
                site_id=handover.site_id,
                handover_id=handover.id,
                kind="handover_assigned",
                recipient_role=iam.ROLE_MEMBER_MANAGER,
                recipient_id=target,
                payload={"contract_id": handover.contract_id, "assigned_by": actor.user_id},
            )
        )
    session.flush()
    session.refresh(handover)
    return handover


def claim(session: Session, actor: iam.Actor, handover_id: uuid.UUID) -> Handover:
    """会员经理领取。

    并发语义：行锁把并发请求排队，CAS 更新（`status='pending_claim'` 且 `claimed_by IS NULL`）
    兜底保证「恰好 1 人成功」；失败方 409 HANDOVER_ALREADY_CLAIMED。
    """
    actor.require(iam.ROLE_MEMBER_MANAGER)
    handover = _load_locked(session, handover_id)
    if handover is None or handover.deleted_at is not None or handover.org_id != actor.org_id:
        raise NotFound("交接单不存在", details={"handover_id": str(handover_id)})
    if handover.site_id != actor.site_id:
        raise Forbidden("只能领取本会所的交接单", details={"site_id": handover.site_id})
    if handover.assigned_manager_id and handover.assigned_manager_id != actor.user_id:
        raise AssignedToOther(
            "该交接单已被会所负责人指定给其他会员经理",
            details={"assigned_manager_id": handover.assigned_manager_id},
        )
    if handover.status == STATUS_CLAIMED:
        raise AlreadyClaimed(
            "交接单已被领取",
            details={"claimed_by": handover.claimed_by},
        )
    if handover.status != STATUS_PENDING_CLAIM:
        raise NotClaimable(
            "该交接单正在退回补充，需签约顾问补齐资料后才能领取",
            details={"status": handover.status, "missing_fields": list(handover.missing_fields or [])},
        )
    # 缺失项以库里的计算结果为准；非空则 422 并列出（AC1）
    pkg.raise_if_incomplete(list(handover.missing_fields or []))

    now = _now()
    result = session.execute(
        update(Handover)
        .where(
            Handover.id == handover_id,
            Handover.status == STATUS_PENDING_CLAIM,
            Handover.claimed_by.is_(None),
            Handover.deleted_at.is_(None),
        )
        .values(
            status=STATUS_CLAIMED,
            claimed_by=actor.user_id,
            claimed_at=now,
            updated_at=now,
            updated_by=actor.user_id,
            crm_sync_status=CRM_PENDING,
            version=Handover.version + 1,
        )
    )
    if result.rowcount != 1:
        # 行锁失效（SQLite）或状态在读取后被改：交给上层重查一次再判定
        session.expire_all()
        current = session.execute(
            select(Handover).where(Handover.id == handover_id)
        ).scalar_one_or_none()
        if current is not None and current.status == STATUS_CLAIMED:
            raise AlreadyClaimed("交接单已被领取", details={"claimed_by": current.claimed_by})
        raise Conflict("交接单状态已变化，请刷新后重试")

    payload = build_crm_payload(handover, actor=actor, claimed_at=now)
    bucket = session.execute(
        select(HandoverOutbox).where(
            HandoverOutbox.handover_id == handover_id,
            HandoverOutbox.event_type == EVENT_CRM_UPSERT,
        )
    ).scalar_one_or_none()
    if bucket is None:
        session.add(
            HandoverOutbox(
                org_id=handover.org_id,
                site_id=handover.site_id,
                handover_id=handover_id,
                event_type=EVENT_CRM_UPSERT,
                status="pending",
                attempts=0,
                next_attempt_at=now,
                payload=payload,
            )
        )
    else:
        # 退回-补充-再领取：复用同一条事件（唯一索引），刷新 payload 与调度时间
        bucket.payload = payload
        bucket.status = "pending"
        bucket.attempts = 0
        bucket.next_attempt_at = now
        bucket.last_error = None
        bucket.updated_at = now
    session.flush()
    session.refresh(handover)
    return handover


def return_for_info(
    session: Session,
    actor: iam.Actor,
    handover_id: uuid.UUID,
    reason: str,
) -> Handover:
    actor.require(iam.ROLE_MEMBER_MANAGER)
    handover = _load_locked(session, handover_id)
    if handover is None or handover.deleted_at is not None or handover.org_id != actor.org_id:
        raise NotFound("交接单不存在", details={"handover_id": str(handover_id)})
    if handover.status != STATUS_CLAIMED:
        raise Conflict("只有已领取的交接单可以退回补充", details={"status": handover.status})
    if handover.claimed_by != actor.user_id:
        raise Forbidden("只有领取人可以退回补充", details={"claimed_by": handover.claimed_by})

    text = (reason or "").strip()
    if len(text) < RETURN_REASON_MIN_CHARS:
        raise ReturnReasonTooShort(
            f"退回原因不少于 {RETURN_REASON_MIN_CHARS} 字",
            details={"min_chars": RETURN_REASON_MIN_CHARS, "actual_chars": len(text)},
        )
    if len(text) > RETURN_REASON_MAX_CHARS:
        raise ReturnReasonTooShort(
            f"退回原因不超过 {RETURN_REASON_MAX_CHARS} 字",
            details={"max_chars": RETURN_REASON_MAX_CHARS, "actual_chars": len(text)},
        )

    now = _now()
    result = session.execute(
        update(Handover)
        .where(
            Handover.id == handover_id,
            Handover.status == STATUS_CLAIMED,
            Handover.claimed_by == actor.user_id,
            Handover.deleted_at.is_(None),
        )
        .values(
            status=STATUS_RETURNED_FOR_INFO,
            claimed_by=None,
            returned_by=actor.user_id,
            returned_at=now,
            returned_reason=text,
            return_count=Handover.return_count + 1,
            updated_at=now,
            updated_by=actor.user_id,
            version=Handover.version + 1,
        )
    )
    if result.rowcount != 1:
        raise Conflict("交接单状态已被其他人改变，请刷新后重试")
    # 通知签约顾问（S3-SALES 的通知中心读取 notifications 表，本单只负责落库）
    session.add(
        Notification(
            org_id=handover.org_id,
            site_id=handover.site_id,
            handover_id=handover.id,
            kind="handover_returned",
            recipient_role=iam.ROLE_ADVISOR,
            recipient_id=handover.signed_by_advisor_id,
            payload={
                "contract_id": handover.contract_id,
                "reason": text,
                "returned_by": actor.user_id,
                "missing_fields": list(handover.missing_fields or []),
            },
        )
    )
    session.flush()
    session.refresh(handover)
    return handover


def build_crm_payload(handover: Handover, *, actor: iam.Actor, claimed_at: datetime) -> dict[str, Any]:
    """CRM 同步载荷：contract_id 作为外部引用，CRM 侧据此幂等 upsert。

    与 S2-CRM `POST /internal/crm/member-companies:upsert` 的字段一一对应，
    对接点见 README；字段缺失时传 null，由 CRM 侧按自己的必填规则处理。
    """
    package = handover.package or {}
    return {
        "external_ref": handover.contract_id,
        "org_id": handover.org_id,
        "site_id": handover.site_id,
        "contract_no": package.get("contract_no") or handover.contract_no,
        "member_company": {
            "name": package.get("company_name"),
            "unified_social_credit_code": (package.get("unified_social_credit_code") or "").upper() or None,
            "seat_count": package.get("seat_count"),
        },
        "contact": {
            "name": package.get("contact_name"),
            "phone": package.get("contact_phone"),
        },
        "owner": {
            "member_manager_id": actor.user_id,
            "member_manager_name": iam.member_name(handover.org_id, handover.site_id, actor.user_id),
        },
        "plan_move_in_date": package.get("plan_move_in_date"),
        "claimed_at": claimed_at.isoformat(),
    }
