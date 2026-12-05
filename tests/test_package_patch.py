"""PATCH /package：只有签约顾问能补、只有两个状态能改、补完立即重算 missing_fields。"""

from __future__ import annotations

from datetime import date

from sqlalchemy import select

from handover.models import STATUS_CLAIMED, STATUS_PENDING_CLAIM, STATUS_RETURNED_FOR_INFO, Handover
from tests.support import (
    ADVISOR_A,
    ADVISOR_A2,
    COMPLETE_PACKAGE,
    MM_A1,
    advisor_headers,
    create_handover,
    manager_headers,
)


def _incomplete_package() -> dict[str, str]:
    package = dict(COMPLETE_PACKAGE)
    package.pop("contact_phone")
    return package


def test_advisor_patch_recomputes_missing_fields(client, db):
    handover = create_handover(db, package=_incomplete_package())
    assert handover.missing_fields == ["contact_phone"]

    resp = client.patch(
        f"/api/sales/handovers/{handover.id}/package",
        json={"contact_phone": "13900000000"},
        headers=advisor_headers(ADVISOR_A),
    )

    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["missing_fields"] == []
    assert body["package"]["contact_phone"] == "13900000000"
    assert body["status"] == STATUS_PENDING_CLAIM


def test_patch_only_touches_supplied_keys(client, db):
    handover = create_handover(db, package=_incomplete_package())

    resp = client.patch(
        f"/api/sales/handovers/{handover.id}/package",
        json={"remark": "客户希望 9 月第一周入驻"},
        headers=advisor_headers(ADVISOR_A),
    )

    assert resp.status_code == 200
    body = resp.json()
    assert body["missing_fields"] == ["contact_phone"], "没补的字段不能被顺手补掉"
    assert body["package"]["contact_name"] == "张三"
    assert body["package"]["remark"] == "客户希望 9 月第一周入驻"


def test_other_advisor_cannot_patch(client, db):
    handover = create_handover(db, package=_incomplete_package())

    resp = client.patch(
        f"/api/sales/handovers/{handover.id}/package",
        json={"contact_phone": "13900000000"},
        headers=advisor_headers(ADVISOR_A2),
    )

    assert resp.status_code == 403
    assert resp.json()["code"] == "FORBIDDEN"


def test_member_manager_cannot_patch(client, db):
    handover = create_handover(db, package=_incomplete_package())

    resp = client.patch(
        f"/api/sales/handovers/{handover.id}/package",
        json={"contact_phone": "13900000000"},
        headers=manager_headers(MM_A1),
    )

    assert resp.status_code == 403
    assert resp.json()["code"] == "ROLE_NOT_ALLOWED"


def test_patch_after_claim_is_rejected(client, db):
    handover = create_handover(db)
    client.post(f"/api/sales/handovers/{handover.id}/claim", headers=manager_headers(MM_A1))

    resp = client.patch(
        f"/api/sales/handovers/{handover.id}/package",
        json={"contact_phone": "13900000000"},
        headers=advisor_headers(ADVISOR_A),
    )

    assert resp.status_code == 409
    assert resp.json()["code"] == "PACKAGE_NOT_EDITABLE"
    assert resp.json()["details"]["status"] == STATUS_CLAIMED


def test_patch_rejects_unknown_field(client, db):
    handover = create_handover(db, package=_incomplete_package())

    resp = client.patch(
        f"/api/sales/handovers/{handover.id}/package",
        json={"status": "claimed"},
        headers=advisor_headers(ADVISOR_A),
    )

    assert resp.status_code == 422
    assert resp.json()["code"] == "INVALID_PAYLOAD"


def test_patch_rejects_invalid_date(client, db):
    handover = create_handover(db, package=_incomplete_package())

    resp = client.patch(
        f"/api/sales/handovers/{handover.id}/package",
        json={"plan_move_in_date": "2026-02-31"},
        headers=advisor_headers(ADVISOR_A),
    )

    assert resp.status_code == 422
    assert resp.json()["code"] == "INVALID_FIELD"


def test_patch_rejects_invalid_credit_code(client, db):
    handover = create_handover(db, package=_incomplete_package())

    resp = client.patch(
        f"/api/sales/handovers/{handover.id}/package",
        json={"unified_social_credit_code": "12345"},
        headers=advisor_headers(ADVISOR_A),
    )

    assert resp.status_code == 422
    assert resp.json()["code"] == "INVALID_FIELD"


def test_patch_rejects_empty_body(client, db):
    handover = create_handover(db, package=_incomplete_package())

    resp = client.patch(
        f"/api/sales/handovers/{handover.id}/package",
        json={},
        headers=advisor_headers(ADVISOR_A),
    )

    assert resp.status_code == 422
    assert resp.json()["code"] == "INVALID_FIELD"


def test_patch_mirrors_plan_move_in_date_column(client, db):
    handover = create_handover(db, package=_incomplete_package())

    resp = client.patch(
        f"/api/sales/handovers/{handover.id}/package",
        json={"plan_move_in_date": "2026-10-15"},
        headers=advisor_headers(ADVISOR_A),
    )

    assert resp.status_code == 200
    db.expire_all()
    stored = db.execute(select(Handover).where(Handover.id == handover.id)).scalar_one()
    assert stored.plan_move_in_date == date(2026, 10, 15)
    assert stored.status == STATUS_PENDING_CLAIM


def test_replenished_returned_handover_returns_to_pending_claim(client, db):
    handover = create_handover(db)
    client.post(f"/api/sales/handovers/{handover.id}/claim", headers=manager_headers(MM_A1))
    client.post(
        f"/api/sales/handovers/{handover.id}/return",
        json={"reason": "联系人手机号有误，请签约顾问核对合同原件"},
        headers=manager_headers(MM_A1),
    )
    db.expire_all()
    assert db.execute(select(Handover).where(Handover.id == handover.id)).scalar_one().status == (
        STATUS_RETURNED_FOR_INFO
    )

    patched = client.patch(
        f"/api/sales/handovers/{handover.id}/package",
        json={"contact_phone": "13711112222"},
        headers=advisor_headers(ADVISOR_A),
    )

    assert patched.status_code == 200
    assert patched.json()["status"] == STATUS_PENDING_CLAIM
    assert patched.json()["missing_fields"] == []
