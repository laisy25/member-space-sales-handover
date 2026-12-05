"""AC3：被指定给会员经理甲的交接单，会员经理乙领取返回 403。

同时覆盖指定接口本身的权限与校验：只有本会所负责人能指定、目标必须是本会所在职会员经理、
已领取的单不能再被指定。
"""

from __future__ import annotations

from sqlalchemy import select

from handover.models import STATUS_CLAIMED, STATUS_PENDING_CLAIM, Handover
from tests.support import (
    MM_A1,
    MM_A2,
    MM_A3,
    MM_B1,
    advisor_headers,
    create_handover,
    lead_headers,
    manager_headers,
    outbox_events,
)


def test_assigned_handover_claim_by_other_manager_returns_403(client, db):
    handover = create_handover(db)

    assigned = client.post(
        f"/api/sales/handovers/{handover.id}/assign",
        json={"manager_id": MM_A1},
        headers=lead_headers(),
    )
    assert assigned.status_code == 200, assigned.text
    assert assigned.json()["assigned_manager_id"] == MM_A1

    resp = client.post(f"/api/sales/handovers/{handover.id}/claim", headers=manager_headers(MM_A2))

    assert resp.status_code == 403
    body = resp.json()
    assert body["code"] == "HANDOVER_ASSIGNED_TO_OTHER"
    assert body["details"]["assigned_manager_id"] == MM_A1
    # 指定 ≠ 领取：状态没变，也没产生 CRM 事件
    db.expire_all()
    stored = db.execute(select(Handover).where(Handover.id == handover.id)).scalar_one()
    assert stored.status == STATUS_PENDING_CLAIM
    assert stored.claimed_by is None
    assert outbox_events(db) == []


def test_assigned_manager_can_still_claim_himself(client, db):
    handover = create_handover(db)
    client.post(
        f"/api/sales/handovers/{handover.id}/assign",
        json={"manager_id": MM_A1},
        headers=lead_headers(),
    )

    resp = client.post(f"/api/sales/handovers/{handover.id}/claim", headers=manager_headers(MM_A1))

    assert resp.status_code == 200, resp.text
    assert resp.json()["status"] == STATUS_CLAIMED
    assert resp.json()["claimed_by"] == MM_A1


def test_third_manager_also_gets_403_not_409(client, db):
    handover = create_handover(db)
    client.post(
        f"/api/sales/handovers/{handover.id}/assign",
        json={"manager_id": MM_A1},
        headers=lead_headers(),
    )

    resp = client.post(f"/api/sales/handovers/{handover.id}/claim", headers=manager_headers(MM_A3))

    assert resp.status_code == 403
    assert resp.json()["code"] == "HANDOVER_ASSIGNED_TO_OTHER"


def test_assign_requires_site_lead_role(client, db):
    handover = create_handover(db)

    resp = client.post(
        f"/api/sales/handovers/{handover.id}/assign",
        json={"manager_id": MM_A2},
        headers=manager_headers(MM_A1),
    )

    assert resp.status_code == 403
    assert resp.json()["code"] == "ROLE_NOT_ALLOWED"
    assert resp.json()["details"]["required_roles"] == ["site_lead"]


def test_advisor_cannot_assign(client, db):
    handover = create_handover(db)

    resp = client.post(
        f"/api/sales/handovers/{handover.id}/assign",
        json={"manager_id": MM_A2},
        headers=advisor_headers(),
    )

    assert resp.status_code == 403
    assert resp.json()["code"] == "ROLE_NOT_ALLOWED"


def test_assign_unknown_manager_returns_422(client, db):
    handover = create_handover(db)

    resp = client.post(
        f"/api/sales/handovers/{handover.id}/assign",
        json={"manager_id": "MM-Z-999"},
        headers=lead_headers(),
    )

    assert resp.status_code == 422
    assert resp.json()["code"] == "UNKNOWN_MANAGER"
    assert resp.json()["details"]["manager_id"] == "MM-Z-999"


def test_assign_manager_from_another_site_is_rejected(client, db):
    handover = create_handover(db)

    resp = client.post(
        f"/api/sales/handovers/{handover.id}/assign",
        json={"manager_id": MM_B1},
        headers=lead_headers(site_id="SITE-A"),
    )

    assert resp.status_code == 422
    assert resp.json()["code"] == "UNKNOWN_MANAGER"


def test_lead_of_other_site_cannot_assign(client, db):
    handover = create_handover(db)

    resp = client.post(
        f"/api/sales/handovers/{handover.id}/assign",
        json={"manager_id": MM_B1},
        headers=lead_headers(site_id="SITE-B"),
    )

    assert resp.status_code == 403


def test_assign_after_claim_is_rejected(client, db):
    handover = create_handover(db)
    client.post(f"/api/sales/handovers/{handover.id}/claim", headers=manager_headers(MM_A1))

    resp = client.post(
        f"/api/sales/handovers/{handover.id}/assign",
        json={"manager_id": MM_A2},
        headers=lead_headers(),
    )

    assert resp.status_code == 409
    assert resp.json()["details"]["status"] == STATUS_CLAIMED


def test_assign_can_be_cleared_with_null(client, db):
    handover = create_handover(db)
    client.post(
        f"/api/sales/handovers/{handover.id}/assign",
        json={"manager_id": MM_A1},
        headers=lead_headers(),
    )

    cleared = client.post(
        f"/api/sales/handovers/{handover.id}/assign",
        json={"manager_id": None},
        headers=lead_headers(),
    )
    assert cleared.status_code == 200
    assert cleared.json()["assigned_manager_id"] is None

    # 取消指定后，任何本会所会员经理都能领取
    claimed = client.post(f"/api/sales/handovers/{handover.id}/claim", headers=manager_headers(MM_A2))
    assert claimed.status_code == 200
