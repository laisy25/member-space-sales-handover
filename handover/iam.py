"""S2-IAM 桩：身份、角色与数据范围。

对接点（README「对接点」一节同步说明）：
- 生产：网关校验 JWT 后把 `org_id / site_id / user_id / roles` 通过内部头（或 mTLS 内部服务）
  传给本服务，本文件替换为调用 S2-IAM `GET /internal/iam/me`；
- 本单只实现「会员经理 / 签约顾问 / 会所负责人」三种角色，其余角色一律 403；
- 会员经理名册（assign 需要校验目标经理属于本会所）也由 S2-IAM 提供，
  这里用 `MEMBERS` 常量桩住，接口签名与真实实现一致（`members_in_site`）。
"""

from __future__ import annotations

from dataclasses import dataclass

from .errors import RoleNotAllowed, Unauthenticated

ROLE_MEMBER_MANAGER = "member_manager"   # 会员经理
ROLE_ADVISOR = "advisor"                 # 招商顾问（签约方）
ROLE_SITE_LEAD = "site_lead"             # 会所负责人
ROLES = (ROLE_MEMBER_MANAGER, ROLE_ADVISOR, ROLE_SITE_LEAD)


@dataclass(frozen=True)
class Actor:
    org_id: str
    site_id: str
    user_id: str
    role: str
    display_name: str = ""

    def require(self, *roles: str) -> None:
        if self.role not in roles:
            raise RoleNotAllowed(
                f"角色 {self.role} 无权执行该操作",
                details={"required_roles": list(roles), "actual_role": self.role},
            )


def actor_from_headers(
    x_org_id: str | None,
    x_site_id: str | None,
    x_user_id: str | None,
    x_role: str | None,
) -> Actor:
    """由内部头还原调用者；缺头视为未认证（401），角色非法视为 403。"""
    if not (x_org_id and x_site_id and x_user_id and x_role):
        raise Unauthenticated("缺少内部身份头（X-Org-Id / X-Site-Id / X-User-Id / X-Role）")
    if x_role not in ROLES:
        raise RoleNotAllowed(f"未知角色 {x_role}", details={"allowed_roles": list(ROLES)})
    return Actor(org_id=x_org_id, site_id=x_site_id, user_id=x_user_id, role=x_role)


# S2-IAM 会员经理名册桩：org_id -> site_id -> {manager_id: 姓名}
MEMBERS: dict[str, dict[str, dict[str, str]]] = {
    "ORG-DEMO": {
        "SITE-A": {
            "MM-A-001": "会员经理甲",
            "MM-A-002": "会员经理乙",
            "MM-A-003": "会员经理丙",
        },
        "SITE-B": {
            "MM-B-001": "会员经理丁",
        },
    }
}


def members_in_site(org_id: str, site_id: str) -> dict[str, str]:
    """S2-IAM 对接：返回本会所在职会员经理。生产替换为一次 HTTP 查询并带 30s 缓存。"""
    return MEMBERS.get(org_id, {}).get(site_id, {})


def member_name(org_id: str, site_id: str, manager_id: str) -> str:
    return members_in_site(org_id, site_id).get(manager_id, manager_id)
