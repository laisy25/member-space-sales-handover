"""AC1：missing_fields 非空时领取返回 422 并列出缺失项（含补齐后再领取的正向路径）。"""

from __future__ import annotations

from sqlalchemy import select

from handover.models import STATUS_CLAIMED, STATUS_PENDING_CLAIM, Handover
from tests.support import (
    ADVISOR_A,
    COMPLETE_PACKAGE,
    MM_A1,
    advisor_headers,
    create_handover,
    manager_headers,
    outbox_events,
)


def test_claim_incomplete_returns_422_with_missing_fields(client, db):
    package = dict(COMPLETE_PACKAGE)
    package.pop("contact_phone")
    package.pop("contract_no")
    handover = create_handover(db, package=package)

    resp = client.post(f"/api/sales/handovers/{handover.id}/claim", headers=manager_headers(MM_A1))

    assert resp.status_code == 422
    body = resp.json()
    assert body["code"] == "HANDOVER_INCOMPLETE"
    assert body["details"]["missing_fields"] == ["contact_phone", "contract_no"]
    assert body["details"]["missing_labels"] == ["联系人手机号", "合同编号"]

    # 失败不得留下任何副作用
    db.expire_all()
    stored = db.execute(select(Handover).where(Handover.id == handover.id)).scalar_one()
    assert stored.status == STATUS_PENDING_CLAIM
    assert stored.claimed_by is None
    assert stored.claimed_at is None
    assert outbox_events(db) == []


def test_claim_with_only_blank_strings_is_also_incomplete(client, db):
    package = dict(COMPLETE_PACKAGE)
    package["contact_phone"] = "   "
    handover = create_handover(db, package=package)

    resp = client.post(f"/api/sales/handovers/{handover.id}/claim", headers=manager_headers(MM_A1))

    assert resp.status_code == 422
    assert resp.json()["details"]["missing_fields"] == ["contact_phone"]


def test_all_six_required_fields_missing_are_listed_in_order(client, db):
    """空资料包：6 个必填项按固定顺序全部列出，前端可逐项高亮。"""
    handover = create_handover(db, package={})

    resp = client.post(f"/api/sales/handovers/{handover.id}/claim", headers=manager_headers(MM_A1))

    assert resp.status_code == 422
    assert resp.json()["details"]["missing_fields"] == [
        "company_name",
        "unified_social_credit_code",
        "contact_name",
        "contact_phone",
        "contract_no",
        "plan_move_in_date",
    ]
    assert len(resp.json()["details"]["missing_labels"]) == 6


def test_advisor_fills_package_then_claim_succeeds(client, db):
    package = dict(COMPLETE_PACKAGE)
    package.pop("unified_social_credit_code")
    handover = create_handover(db, package=package, advisor_id=ADVISOR_A)

    patched = client.patch(
        f"/api/sales/handovers/{handover.id}/package",
        json={"unified_social_credit_code": "91310000MA1FL0XX0X"},
        headers=advisor_headers(ADVISOR_A),
    )
    assert patched.status_code == 200, patched.text
    assert patched.json()["missing_fields"] == []

    claimed = client.post(f"/api/sales/handovers/{handover.id}/claim", headers=manager_headers(MM_A1))
    assert claimed.status_code == 200, claimed.text
    payload = claimed.json()
    assert payload["status"] == STATUS_CLAIMED
    assert payload["claimed_by"] == MM_A1
    assert payload["claimed_at"] is not None


def test_complete_claim_writes_single_outbox_event(client, db):
    handover = create_handover(db)

    resp = client.post(f"/api/sales/handovers/{handover.id}/claim", headers=manager_headers(MM_A1))

    assert resp.status_code == 200
    events = outbox_events(db)
    assert len(events) == 1
    event = events[0]
    assert event.event_type == "crm_upsert"
    assert event.status == "pending"
    assert event.attempts == 0
    # contract_id 是 CRM 侧的外部引用，必须在事件里就能看到
    assert event.payload["external_ref"] == handover.contract_id
    assert event.payload["owner"]["member_manager_id"] == MM_A1
