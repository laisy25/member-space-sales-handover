"""POST /return：会员经理退回补充（原因 ≥10 字）、通知签约顾问、状态机回到可补充。"""

from __future__ import annotations

from sqlalchemy import select

from handover.models import STATUS_CLAIMED, STATUS_RETURNED_FOR_INFO, Handover
from tests.support import (
    ADVISOR_A,
    MM_A1,
    MM_A2,
    advisor_headers,
    create_handover,
    manager_headers,
    notifications,
    outbox_events,
)

REASON = "联系人手机号与合同原件不一致，请签约顾问核对后补充"


def _claimed_handover(client, db):
    handover = create_handover(db)
    resp = client.post(f"/api/sales/handovers/{handover.id}/claim", headers=manager_headers(MM_A1))
    assert resp.status_code == 200, resp.text
    return handover


def test_return_sets_status_and_notifies_advisor(client, db):
    handover = _claimed_handover(client, db)

    resp = client.post(
        f"/api/sales/handovers/{handover.id}/return",
        json={"reason": REASON},
        headers=manager_headers(MM_A1),
    )

    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["status"] == STATUS_RETURNED_FOR_INFO
    assert body["claimed_by"] is None
    assert body["returned_reason"] == REASON
    assert body["return_count"] == 1
    assert body["returned_by"] == MM_A1

    notes = notifications(db, kind="handover_returned")
    assert len(notes) == 1
    assert notes[0].recipient_role == "advisor"
    assert notes[0].recipient_id == ADVISOR_A
    assert notes[0].payload["reason"] == REASON
    assert notes[0].payload["contract_id"] == handover.contract_id


def test_return_reason_shorter_than_10_chars_is_rejected(client, db):
    handover = _claimed_handover(client, db)

    resp = client.post(
        f"/api/sales/handovers/{handover.id}/return",
        json={"reason": "电话有误"},  # 4 个字
        headers=manager_headers(MM_A1),
    )

    assert resp.status_code == 422
    body = resp.json()
    assert body["code"] == "RETURN_REASON_TOO_SHORT"
    assert body["details"]["min_chars"] == 10
    assert body["details"]["actual_chars"] == 4

    db.expire_all()
    stored = db.execute(select(Handover).where(Handover.id == handover.id)).scalar_one()
    assert stored.status == STATUS_CLAIMED, "校验失败不能改状态"
    assert notifications(db, kind="handover_returned") == []


def test_return_reason_boundary_nine_and_ten_chars(client, db):
    nine = "一二三四五六七八九"
    ten = "一二三四五六七八九十"
    assert len(nine) == 9 and len(ten) == 10

    first = _claimed_handover(client, db)
    rejected = client.post(
        f"/api/sales/handovers/{first.id}/return",
        json={"reason": nine},
        headers=manager_headers(MM_A1),
    )
    assert rejected.status_code == 422

    second = _claimed_handover(client, db)
    accepted = client.post(
        f"/api/sales/handovers/{second.id}/return",
        json={"reason": ten},
        headers=manager_headers(MM_A1),
    )
    assert accepted.status_code == 200
    assert accepted.json()["returned_reason"] == ten


def test_only_claimer_can_return(client, db):
    handover = _claimed_handover(client, db)

    resp = client.post(
        f"/api/sales/handovers/{handover.id}/return",
        json={"reason": REASON},
        headers=manager_headers(MM_A2),
    )

    assert resp.status_code == 403
    assert resp.json()["code"] == "FORBIDDEN"


def test_return_on_pending_handover_is_conflict(client, db):
    handover = create_handover(db)

    resp = client.post(
        f"/api/sales/handovers/{handover.id}/return",
        json={"reason": REASON},
        headers=manager_headers(MM_A1),
    )

    assert resp.status_code == 409
    assert resp.json()["details"]["status"] == "pending_claim"


def test_claim_while_returned_for_info_is_not_claimable(client, db):
    handover = _claimed_handover(client, db)
    client.post(
        f"/api/sales/handovers/{handover.id}/return",
        json={"reason": REASON},
        headers=manager_headers(MM_A1),
    )

    resp = client.post(f"/api/sales/handovers/{handover.id}/claim", headers=manager_headers(MM_A2))

    assert resp.status_code == 409
    assert resp.json()["code"] == "HANDOVER_NOT_CLAIMABLE"


def test_reclaim_after_replenish_reuses_single_outbox_event(client, db):
    handover = _claimed_handover(client, db)
    assert len(outbox_events(db)) == 1

    client.post(
        f"/api/sales/handovers/{handover.id}/return",
        json={"reason": REASON},
        headers=manager_headers(MM_A1),
    )
    # 顾问先把手机号改错（清空），此时仍缺项，状态保持 returned_for_info
    cleared = client.patch(
        f"/api/sales/handovers/{handover.id}/package",
        json={"contact_phone": ""},
        headers=advisor_headers(ADVISOR_A),
    )
    assert cleared.status_code == 200
    assert cleared.json()["status"] == STATUS_RETURNED_FOR_INFO
    assert cleared.json()["missing_fields"] == ["contact_phone"]

    refilled = client.patch(
        f"/api/sales/handovers/{handover.id}/package",
        json={"contact_phone": "13600001111"},
        headers=advisor_headers(ADVISOR_A),
    )
    assert refilled.status_code == 200
    assert refilled.json()["status"] == "pending_claim"

    reclaimed = client.post(f"/api/sales/handovers/{handover.id}/claim", headers=manager_headers(MM_A2))
    assert reclaimed.status_code == 200, reclaimed.text
    assert reclaimed.json()["claimed_by"] == MM_A2

    events = outbox_events(db)
    assert len(events) == 1, "退回-补充-再领取必须复用同一条 outbox 事件（唯一索引）"
    assert events[0].attempts == 0
    assert events[0].status == "pending"
    assert events[0].payload["owner"]["member_manager_id"] == MM_A2
    assert events[0].payload["contact"]["phone"] == "13600001111"
