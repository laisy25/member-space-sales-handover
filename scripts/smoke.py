"""端到端冒烟：真起 uvicorn、真打 HTTP、真走 outbox（CRM 用桩）。

    python scripts/smoke.py --base http://127.0.0.1:8085 --token smoke-token

流程：插一条交接单 → 领取（200）→ 再领一次（409）→ drain outbox（synced=1）→
查详情（crm_sync_status=synced）→ 顾问视角列表（0 条）→ 清理。
回环地址显式 trust_env=False，避免本机代理变量把 127.0.0.1 拦掉。
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import uuid
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from sqlalchemy import create_engine, text  # noqa: E402

PACKAGE = {
    "company_name": "示例智造（虚构）有限公司",
    "unified_social_credit_code": "91310000MA1FL0XX0X",
    "contact_name": "张三",
    "contact_phone": "13800000000",
    "contract_no": "HT-SMOKE-001",
    "plan_move_in_date": "2026-09-01",
}


def manager_headers() -> dict[str, str]:
    return {"X-Org-Id": "ORG-DEMO", "X-Site-Id": "SITE-A",
            "X-User-Id": "MM-A-001", "X-Role": "member_manager"}


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--base", default="http://127.0.0.1:8085")
    parser.add_argument("--token", default="smoke-token")
    parser.add_argument("--database-url", default=os.environ.get("HANDOVER_DATABASE_URL", ""))
    args = parser.parse_args()

    engine = create_engine(args.database_url, future=True)
    handover_id = uuid.uuid4()
    contract_id = f"CT-SMOKE-{handover_id.hex[:8]}"

    with engine.begin() as conn:
        conn.execute(
            text(
                """
                INSERT INTO sales_handovers
                  (id, org_id, site_id, contract_id, contract_no, company_name, status, package,
                   missing_fields, signed_by_advisor_id, return_count, crm_sync_status, version,
                   created_at, created_by, updated_at, updated_by)
                VALUES
                  (:id, 'ORG-DEMO', 'SITE-A', :contract_id, 'HT-SMOKE-001', :company, 'pending_claim',
                   CAST(:package AS json), CAST('[]' AS json), 'AD-A-001', 0, 'pending', 0,
                   now(), 'system', now(), 'system')
                """
            ),
            {
                "id": str(handover_id),
                "contract_id": contract_id,
                "company": PACKAGE["company_name"],
                "package": json.dumps(PACKAGE, ensure_ascii=False),
            },
        )

    failures: list[str] = []
    with httpx.Client(base_url=args.base, timeout=10.0, trust_env=False) as client:
        health = client.get("/healthz")
        print("healthz:", health.status_code, health.json())
        _expect(failures, "healthz 200", health.status_code == 200)

        claim = client.post(f"/api/sales/handovers/{handover_id}/claim", headers=manager_headers())
        print("claim:", claim.status_code, claim.json().get("status"), claim.json().get("claimed_by"))
        _expect(failures, "claim 200", claim.status_code == 200)
        _expect(failures, "claim 状态 claimed", claim.json().get("status") == "claimed")

        again = client.post(f"/api/sales/handovers/{handover_id}/claim", headers=manager_headers())
        print("claim again:", again.status_code, again.json().get("code"))
        _expect(failures, "重复领取 409", again.status_code == 409)

        drain = client.post("/internal/outbox/drain", headers={"X-Internal-Token": args.token})
        print("drain:", drain.status_code, drain.json())
        _expect(failures, "drain 200", drain.status_code == 200)
        _expect(failures, "drain synced=1", drain.json().get("synced") == 1)

        detail = client.get(f"/api/sales/handovers/{handover_id}", headers=manager_headers())
        print("detail crm_sync_status:", detail.json().get("crm_sync_status"),
              "enterprise:", detail.json().get("crm_enterprise_ref"))
        _expect(failures, "CRM 已同步", detail.json().get("crm_sync_status") == "synced")

        advisor = client.get(
            "/api/sales/handovers",
            headers={"X-Org-Id": "ORG-DEMO", "X-Site-Id": "SITE-A",
                     "X-User-Id": "AD-A-999", "X-Role": "advisor"},
        )
        print("advisor list total:", advisor.json().get("total"))
        _expect(failures, "其他顾问看不到", advisor.json().get("total") == 0)

        anon = client.get("/api/sales/handovers")
        print("无身份头:", anon.status_code, anon.json().get("code"))
        _expect(failures, "无身份头 401", anon.status_code == 401)

    with engine.begin() as conn:
        conn.execute(text("DELETE FROM crm_sync_attempts WHERE handover_id = :id"), {"id": str(handover_id)})
        conn.execute(text("DELETE FROM handover_outbox WHERE handover_id = :id"), {"id": str(handover_id)})
        conn.execute(text("DELETE FROM notifications WHERE handover_id = :id"), {"id": str(handover_id)})
        conn.execute(text("DELETE FROM sales_handovers WHERE id = :id"), {"id": str(handover_id)})
    engine.dispose()

    if failures:
        print("\n❌ 冒烟失败：", "；".join(failures))
        return 1
    print("\n✅ 冒烟通过：领取 → 并发拒绝 → outbox 同步 → CRM synced → 数据范围生效")
    return 0


def _expect(failures: list[str], label: str, ok: bool) -> None:
    if not ok:
        failures.append(label)


if __name__ == "__main__":
    raise SystemExit(main())
