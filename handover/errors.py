"""领域错误：统一映射成 `{code, message, details}` 的 JSON 响应。

平台接口约定业务错误用稳定的字符串 code，而不是让调用方去猜中文文案，
所以每个错误类都有固定的 `status_code` 与 `code`。
"""

from __future__ import annotations

from typing import Any


class DomainError(Exception):
    status_code = 400
    code = "DOMAIN_ERROR"

    def __init__(self, message: str, *, details: dict[str, Any] | None = None) -> None:
        super().__init__(message)
        self.message = message
        self.details = details or {}

    def to_payload(self) -> dict[str, Any]:
        return {"code": self.code, "message": self.message, "details": self.details}


class Unauthenticated(DomainError):
    status_code = 401
    code = "UNAUTHENTICATED"


class Forbidden(DomainError):
    status_code = 403
    code = "FORBIDDEN"


class NotFound(DomainError):
    status_code = 404
    code = "NOT_FOUND"


class Conflict(DomainError):
    status_code = 409
    code = "CONFLICT"


class Unprocessable(DomainError):
    status_code = 422
    code = "UNPROCESSABLE"


class HandoverIncomplete(Unprocessable):
    """领取时资料不全：必须把缺失项一条条列出来，前端才能直接高亮表单。"""

    code = "HANDOVER_INCOMPLETE"

    def __init__(self, missing_fields: list[str], labels: dict[str, str]) -> None:
        super().__init__(
            "交接资料不完整，请签约顾问补充后再领取",
            details={
                "missing_fields": missing_fields,
                "missing_labels": [labels.get(f, f) for f in missing_fields],
            },
        )


class AlreadyClaimed(Conflict):
    """并发领取的失败方，或对已领取单再次领取。"""

    code = "HANDOVER_ALREADY_CLAIMED"


class NotClaimable(Conflict):
    """状态机不允许领取（例如退回补充后尚未补齐）。"""

    code = "HANDOVER_NOT_CLAIMABLE"


class AssignedToOther(Forbidden):
    """交接单已被会所负责人指定给别的会员经理。"""

    code = "HANDOVER_ASSIGNED_TO_OTHER"


class PackageNotEditable(Conflict):
    """只有 pending_claim / returned_for_info 两个状态允许补充资料。"""

    code = "PACKAGE_NOT_EDITABLE"


class ReturnReasonTooShort(Unprocessable):
    code = "RETURN_REASON_TOO_SHORT"


class InvalidField(Unprocessable):
    code = "INVALID_FIELD"


class UnknownManager(Unprocessable):
    code = "UNKNOWN_MANAGER"


class RoleNotAllowed(Forbidden):
    code = "ROLE_NOT_ALLOWED"
