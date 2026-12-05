"""S2-CRM 对接：会员企业 / 联系人 / 会员经理归属 / 计划入驻日期 / 合同编号。

- `HttpCrmClient`：真实实现，地址与令牌只从环境变量读（CRM_API_BASE_URL / CRM_API_TOKEN），
  走 S2-CRM 的 `POST /internal/crm/member-companies:upsert`，以 `external_ref = contract_id`
  做幂等（服务端按外部引用 upsert，重复调用不产生第二家企业）。
- `StubCrmClient`：CRM 尚未就绪时的桩，可注入「前 N 次失败」「延迟」「返回固定企业号」，
  用来验证 outbox 的退避与最终失败告警。
- `FailingCrmClient`：永远失败，供 outbox 死信测试与本地演练使用。

契约（桩与真实现同一签名）：`upsert_member_company(payload) -> dict`，返回至少含
`{"enterprise_id": str, "contract_id": str, "idempotent": bool}`；不可重试的错误抛 `CrmPermanentError`。
"""

from __future__ import annotations

import os
import time
from dataclasses import dataclass, field
from typing import Any, Protocol


class CrmError(Exception):
    """CRM 调用失败（可重试）。"""


class CrmPermanentError(CrmError):
    """CRM 明确拒绝（4xx 参数错误等）：不重试，直接进死信。"""


class CrmClient(Protocol):
    def upsert_member_company(self, payload: dict[str, Any]) -> dict[str, Any]: ...


@dataclass
class StubCrmClient:
    """CRM 桩。

    fail_times: 前 N 次调用抛 CrmError，之后成功（用于验证退避曲线）；
    latency: 模拟网络耗时；
    enterprise_id: 幂等返回的企业号（同一 contract_id 永远相同）。
    """

    fail_times: int = 0
    latency: float = 0.0
    enterprise_id: str = "ENT-DEMO-0001"
    calls: list[dict[str, Any]] = field(default_factory=list)
    failures: list[str] = field(default_factory=list)
    _store: dict[str, str] = field(default_factory=dict)

    def upsert_member_company(self, payload: dict[str, Any]) -> dict[str, Any]:
        self.calls.append(payload)
        if self.latency:
            time.sleep(self.latency)
        if len(self.calls) <= self.fail_times:
            message = f"CRM 上游 503（第 {len(self.calls)} 次调用）"
            self.failures.append(message)
            raise CrmError(message)
        contract_id = str(payload.get("external_ref") or "")
        created = contract_id not in self._store
        self._store[contract_id] = self._store.get(contract_id, self.enterprise_id_for(contract_id))
        return {
            "enterprise_id": self._store[contract_id],
            "contract_id": contract_id,
            "idempotent": not created,
        }

    def enterprise_id_for(self, contract_id: str) -> str:
        return f"{self.enterprise_id}-{contract_id}"


@dataclass
class FailingCrmClient:
    """永远失败的 CRM 桩（演练 / 死信测试）。"""

    message: str = "CRM 上游持续不可用"
    calls: list[dict[str, Any]] = field(default_factory=list)

    def upsert_member_company(self, payload: dict[str, Any]) -> dict[str, Any]:
        self.calls.append(payload)
        raise CrmError(self.message)


@dataclass
class HttpCrmClient:
    """真实 CRM 客户端（S2-CRM）。超时/连接错误按可重试处理，4xx 视为永久失败。"""

    base_url: str
    token: str
    timeout: float = 5.0
    path: str = "/internal/crm/member-companies:upsert"

    @classmethod
    def from_env(cls) -> "HttpCrmClient":
        base = os.environ.get("CRM_API_BASE_URL", "").strip()
        token = os.environ.get("CRM_API_TOKEN", "").strip()
        if not base or not token:
            raise CrmPermanentError("未配置 CRM_API_BASE_URL / CRM_API_TOKEN")
        return cls(base_url=base.rstrip("/"), token=token,
                   timeout=float(os.environ.get("CRM_API_TIMEOUT_SECONDS", "5")))

    def upsert_member_company(self, payload: dict[str, Any]) -> dict[str, Any]:
        import httpx  # 局部导入：单测不依赖网络栈也能跑

        headers = {"Authorization": f"Bearer {self.token}", "Idempotency-Key": str(payload.get("external_ref"))}
        try:
            # trust_env=False：显式忽略本机代理变量，避免自签证书的内网地址被代理拦掉
            with httpx.Client(base_url=self.base_url, timeout=self.timeout, trust_env=False) as client:
                resp = client.post(self.path, json=payload, headers=headers)
        except (httpx.TimeoutException, httpx.TransportError) as exc:
            raise CrmError(f"CRM 网络异常: {exc}") from exc
        if resp.status_code >= 500:
            raise CrmError(f"CRM 5xx: {resp.status_code} {resp.text[:200]}")
        if resp.status_code >= 400:
            raise CrmPermanentError(f"CRM 拒绝: {resp.status_code} {resp.text[:200]}")
        data = resp.json()
        data.setdefault("enterprise_id", data.get("enterprise", {}).get("id"))
        return data


def client_from_env() -> CrmClient:
    """运行时选择：配了 CRM_API_BASE_URL 就用真实客户端，否则用桩（README 已写明对接点）。"""
    if os.environ.get("CRM_API_BASE_URL", "").strip():
        return HttpCrmClient.from_env()
    return StubCrmClient(enterprise_id=os.environ.get("CRM_STUB_ENTERPRISE_ID", "ENT-DEMO-0001"))
