"""请求 / 响应模型（Pydantic v2）。OpenAPI 由这些模型生成，前端直接按 schema 写表单。"""

from __future__ import annotations

import uuid
from datetime import date, datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

Status = Literal["pending_claim", "claimed", "returned_for_info"]
CrmStatus = Literal["pending", "synced", "failed"]


class HandoverOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    org_id: str
    site_id: str
    contract_id: str
    contract_no: str | None = None
    company_name: str | None = None
    status: Status
    package: dict[str, Any]
    missing_fields: list[str]
    signed_by_advisor_id: str
    assigned_manager_id: str | None = None
    assigned_at: datetime | None = None
    claimed_by: str | None = None
    claimed_at: datetime | None = None
    returned_by: str | None = None
    returned_at: datetime | None = None
    returned_reason: str | None = None
    return_count: int
    crm_sync_status: CrmStatus
    crm_enterprise_ref: str | None = None
    crm_synced_at: datetime | None = None
    plan_move_in_date: date | None = None
    version: int
    created_at: datetime
    updated_at: datetime


class HandoverListOut(BaseModel):
    items: list[HandoverOut]
    total: int
    limit: int
    offset: int


class PackagePatchIn(BaseModel):
    """补充资料：只允许合同资料包字段，其余字段由服务端拒绝（422 INVALID_FIELD）。"""

    model_config = ConfigDict(extra="forbid")

    company_name: str | None = None
    unified_social_credit_code: str | None = None
    contact_name: str | None = None
    contact_phone: str | None = None
    contract_no: str | None = None
    plan_move_in_date: str | None = Field(default=None, description="YYYY-MM-DD")
    seat_count: str | None = None
    remark: str | None = None


class AssignIn(BaseModel):
    manager_id: str | None = Field(default=None, description="目标会员经理；传 null 表示取消指定")


class ReturnIn(BaseModel):
    reason: str = Field(description="退回原因，不少于 10 个字符")


class ErrorOut(BaseModel):
    code: str
    message: str
    details: dict[str, Any] = Field(default_factory=dict)


class DrainOut(BaseModel):
    processed: int
    synced: int
    retried: int
    failed: int
    skipped: int
    errors: list[str] = Field(default_factory=list)
