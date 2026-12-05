"""合同资料包字段定义与缺失项计算。

缺失项完全由服务端计算并落库（`sales_handovers.missing_fields`），
PATCH /package 之后立即重算；领取接口只读这个字段，不再临时判断，
这样「谁能领取」在列表页与领取瞬间是同一套事实。
"""

from __future__ import annotations

import re
from datetime import date
from typing import Any

from .errors import HandoverIncomplete, InvalidField

# 合同资料包必须齐备的字段（顺序即前端表单顺序）
REQUIRED_FIELDS: tuple[str, ...] = (
    "company_name",
    "unified_social_credit_code",
    "contact_name",
    "contact_phone",
    "contract_no",
    "plan_move_in_date",
)

FIELD_LABELS: dict[str, str] = {
    "company_name": "会员企业名称",
    "unified_social_credit_code": "统一社会信用代码",
    "contact_name": "联系人姓名",
    "contact_phone": "联系人手机号",
    "contract_no": "合同编号",
    "plan_move_in_date": "计划入驻日期",
    "seat_count": "工位数",
    "remark": "备注",
}

# 允许 PATCH 的字段（状态字段、claimed_by 等一律不可由前端改）
PATCHABLE_FIELDS = tuple(REQUIRED_FIELDS) + ("seat_count", "remark")

_CREDIT_CODE_RE = re.compile(r"^[0-9A-Z]{18}$")
_PHONE_RE = re.compile(r"^\+?[0-9][0-9\-\s]{4,19}$")
_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


def is_blank(value: Any) -> bool:
    if value is None:
        return True
    if isinstance(value, str):
        return not value.strip()
    return False


def compute_missing_fields(package: dict[str, Any]) -> list[str]:
    """按 REQUIRED_FIELDS 顺序返回缺失字段名列表。"""
    return [field for field in REQUIRED_FIELDS if is_blank(package.get(field))]


def validate_patch(patch: dict[str, Any]) -> None:
    """PATCH 入参校验；非法输入 422 INVALID_FIELD，而不是静默忽略。"""
    if not isinstance(patch, dict) or not patch:
        raise InvalidField("补充资料不能为空")
    unknown = [k for k in patch if k not in PATCHABLE_FIELDS]
    if unknown:
        raise InvalidField(
            "存在不可修改的字段",
            details={"unknown_fields": unknown, "patchable_fields": list(PATCHABLE_FIELDS)},
        )
    for field, value in patch.items():
        if value is None:
            continue
        if not isinstance(value, str):
            raise InvalidField(f"{FIELD_LABELS.get(field, field)} 必须是字符串", details={"field": field})
        text = value.strip()
        if field == "unified_social_credit_code" and text and not _CREDIT_CODE_RE.match(text.upper()):
            raise InvalidField("统一社会信用代码须为 18 位数字或大写字母", details={"field": field})
        if field == "contact_phone" and text and not _PHONE_RE.match(text):
            raise InvalidField("联系人手机号格式不正确", details={"field": field})
        if field == "plan_move_in_date" and text:
            if not _DATE_RE.match(text):
                raise InvalidField("计划入驻日期须为 YYYY-MM-DD", details={"field": field})
            try:
                date.fromisoformat(text)
            except ValueError as exc:  # 2026-02-31 这类
                raise InvalidField("计划入驻日期不是合法日期", details={"field": field}) from exc
        if field == "seat_count" and text and not text.isdigit():
            raise InvalidField("工位数必须是整数", details={"field": field})


def merge_package(current: dict[str, Any], patch: dict[str, Any]) -> dict[str, Any]:
    """只覆盖传入的键，保留其余字段；空字符串视为清空（据此重新计算 missing_fields）。"""
    merged = dict(current or {})
    for key, value in patch.items():
        merged[key] = value.strip() if isinstance(value, str) else value
    return merged


def raise_if_incomplete(missing: list[str]) -> None:
    if missing:
        raise HandoverIncomplete(missing, FIELD_LABELS)
