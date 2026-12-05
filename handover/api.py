"""HTTP 层：6 个交接接口 + 1 个运维用的 outbox drain。

事务边界在这里：读接口只用会话不提交；写接口在服务层 flush 成功后 commit，
保证「状态变更 + outbox 事件 + 通知」原子落库。
"""

from __future__ import annotations

import os
import uuid

from fastapi import APIRouter, Depends, Header, Query
from sqlalchemy.orm import Session

from . import crm as crm_module
from . import iam, outbox, service
from .db import get_session
from .errors import Forbidden
from .models import Handover
from .schemas import AssignIn, DrainOut, ErrorOut, HandoverListOut, HandoverOut, PackagePatchIn, ReturnIn

router = APIRouter(prefix="/api/sales/handovers", tags=["sales-handovers"])
internal_router = APIRouter(prefix="/internal", tags=["internal"])

ERROR_RESPONSES = {
    401: {"model": ErrorOut, "description": "未认证"},
    403: {"model": ErrorOut, "description": "无权限（角色 / 数据范围 / 已指定他人）"},
    404: {"model": ErrorOut, "description": "不存在或不在数据范围内"},
    409: {"model": ErrorOut, "description": "状态冲突（并发领取失败、状态不允许）"},
    422: {"model": ErrorOut, "description": "资料不全或入参非法"},
}


def get_actor(
    x_org_id: str | None = Header(default=None, alias="X-Org-Id"),
    x_site_id: str | None = Header(default=None, alias="X-Site-Id"),
    x_user_id: str | None = Header(default=None, alias="X-User-Id"),
    x_role: str | None = Header(default=None, alias="X-Role"),
) -> iam.Actor:
    """S2-IAM 对接点：生产由网关注入这四个内部头（或换成 JWT 校验），签名不变。"""
    return iam.actor_from_headers(x_org_id, x_site_id, x_user_id, x_role)


@router.get("", response_model=HandoverListOut, responses=ERROR_RESPONSES, summary="交接单列表（按角色收窄数据范围）")
def list_handovers(
    status: str | None = Query(default=None, description="pending_claim / claimed / returned_for_info"),
    limit: int = Query(default=service.DEFAULT_PAGE_SIZE, ge=1, le=service.MAX_PAGE_SIZE),
    offset: int = Query(default=0, ge=0),
    session: Session = Depends(get_session),
    actor: iam.Actor = Depends(get_actor),
) -> HandoverListOut:
    page = service.list_handovers(session, actor, status=status, limit=limit, offset=offset)
    return HandoverListOut(
        items=[HandoverOut.model_validate(h) for h in page.items],
        total=page.total,
        limit=page.limit,
        offset=page.offset,
    )


@router.get("/{hid}", response_model=HandoverOut, responses=ERROR_RESPONSES, summary="交接单详情")
def get_handover(
    hid: uuid.UUID,
    session: Session = Depends(get_session),
    actor: iam.Actor = Depends(get_actor),
) -> HandoverOut:
    return HandoverOut.model_validate(service.get_handover(session, actor, hid))


@router.patch(
    "/{hid}/package",
    response_model=HandoverOut,
    responses=ERROR_RESPONSES,
    summary="签约顾问补充资料（pending_claim / returned_for_info 可改，补齐后自动回到 pending_claim）",
)
def patch_package(
    hid: uuid.UUID,
    body: PackagePatchIn,
    session: Session = Depends(get_session),
    actor: iam.Actor = Depends(get_actor),
) -> HandoverOut:
    patch = {k: v for k, v in body.model_dump(exclude_unset=True).items()}
    if not patch:
        from .errors import InvalidField

        raise InvalidField("补充资料不能为空")
    handover = service.patch_package(session, actor, hid, patch)
    session.commit()
    return HandoverOut.model_validate(handover)


@router.post(
    "/{hid}/assign",
    response_model=HandoverOut,
    responses=ERROR_RESPONSES,
    summary="会所负责人指定目标会员经理（指定后只有该经理可领取，仍需对方领取）",
)
def assign(
    hid: uuid.UUID,
    body: AssignIn,
    session: Session = Depends(get_session),
    actor: iam.Actor = Depends(get_actor),
) -> HandoverOut:
    handover = service.assign_manager(session, actor, hid, body.manager_id)
    session.commit()
    return HandoverOut.model_validate(handover)


@router.post(
    "/{hid}/claim",
    response_model=HandoverOut,
    responses=ERROR_RESPONSES,
    summary="会员经理领取（资料不全 422 / 并发只有 1 人成功，其余 409）",
)
def claim(
    hid: uuid.UUID,
    session: Session = Depends(get_session),
    actor: iam.Actor = Depends(get_actor),
) -> HandoverOut:
    handover = service.claim(session, actor, hid)
    session.commit()
    return HandoverOut.model_validate(handover)


@router.post(
    "/{hid}/return",
    response_model=HandoverOut,
    responses=ERROR_RESPONSES,
    summary="会员经理退回补充（原因 ≥10 字，通知签约顾问）",
)
def return_for_info(
    hid: uuid.UUID,
    body: ReturnIn,
    session: Session = Depends(get_session),
    actor: iam.Actor = Depends(get_actor),
) -> HandoverOut:
    handover = service.return_for_info(session, actor, hid, body.reason)
    session.commit()
    return HandoverOut.model_validate(handover)


def _require_internal_token(x_internal_token: str | None) -> None:
    expected = os.environ.get("OUTBOX_DRAIN_TOKEN", "").strip()
    if not expected or x_internal_token != expected:
        raise Forbidden("需要内部令牌 X-Internal-Token 才能触发 outbox drain")


@internal_router.post(
    "/outbox/drain",
    response_model=DrainOut,
    responses={403: {"model": ErrorOut}},
    summary="运维触发一次 CRM 同步 outbox（生产由独立 worker 定时调用，此处便于演练）",
)
def drain_outbox(
    x_internal_token: str | None = Header(default=None, alias="X-Internal-Token"),
    session: Session = Depends(get_session),
) -> DrainOut:
    _require_internal_token(x_internal_token)
    result = outbox.drain(session, crm_module.client_from_env())
    return DrainOut(**result.as_dict())


__all__ = ["router", "internal_router", "get_actor", "Handover"]
