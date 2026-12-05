"""AC4：CRM 桩连续失败 5 次后 crm_sync_status=failed。

退避用注入的 `now` 驱动，测试里不真的 sleep（1、5、30 分钟）。
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

from sqlalchemy import select

from handover import crm as crm_module
from handover import outbox
from handover.models import CRM_FAILED, CRM_SYNCED, Handover, HandoverOutbox
from tests.support import (
    MM_A1,
    attempts,
    create_handover,
    as_utc,
    manager_headers,
    notifications,
    outbox_events,
)

BASE = datetime(2026, 12, 6, 9, 0, tzinfo=timezone.utc)


def _seed_claimed(client, db, *, next_at: datetime = BASE):
    handover = create_handover(db)
    resp = client.post(f"/api/sales/handovers/{handover.id}/claim", headers=manager_headers(MM_A1))
    assert resp.status_code == 200, resp.text
    db.expire_all()
    event = outbox_events(db)[0]
    event.next_attempt_at = next_at
    db.commit()
    return handover


def _event(db) -> HandoverOutbox:
    db.expire_all()
    return db.execute(select(HandoverOutbox)).scalars().one()


def _handover(db, hid) -> Handover:
    db.expire_all()
    return db.get(Handover, hid)


def test_backoff_schedule_is_1_5_30_minutes():
    from handover.outbox import backoff_for

    assert backoff_for(1) == timedelta(minutes=1)
    assert backoff_for(2) == timedelta(minutes=5)
    assert backoff_for(3) == timedelta(minutes=30)
    assert backoff_for(4) == timedelta(minutes=30)
    assert backoff_for(5) == timedelta(minutes=30)


def test_drain_only_processes_due_events(client, db):
    crm = crm_module.StubCrmClient()
    _seed_claimed(client, db, next_at=BASE + timedelta(minutes=10))

    result = outbox.drain(db, crm, now=BASE)

    assert result.processed == 0
    assert result.as_dict() == {
        "processed": 0,
        "synced": 0,
        "retried": 0,
        "failed": 0,
        "skipped": 0,
        "errors": [],
    }
    assert crm.calls == []


def test_crm_stub_five_failures_marks_failed(client, db):
    """AC4 主用例：5 次失败后 crm_sync_status=failed，并通知技术负责人。"""
    crm = crm_module.StubCrmClient(fail_times=10)
    handover = _seed_claimed(client, db)

    clock = BASE
    expected_waits = [1, 5, 30, 30]
    for index, wait_minutes in enumerate(expected_waits):
        result = outbox.drain(db, crm, now=clock)
        assert result.retried == 1, result.as_dict()
        assert result.failed == 0
        event = _event(db)
        assert event.attempts == index + 1
        assert event.status == "pending"
        assert as_utc(event.next_attempt_at) == clock + timedelta(minutes=wait_minutes)
        assert "503" in (event.last_error or "")
        clock = as_utc(event.next_attempt_at)

    final = outbox.drain(db, crm, now=clock)

    assert final.failed == 1
    assert final.retried == 0
    assert len(crm.calls) == 5

    event = _event(db)
    assert event.status == "failed"
    assert event.attempts == 5
    assert _handover(db, handover.id).crm_sync_status == CRM_FAILED

    rows = attempts(db)
    assert len(rows) == 5
    assert [row.ok for row in rows] == [False] * 5
    assert [row.attempt_no for row in rows] == [1, 2, 3, 4, 5]

    alerts = notifications(db, kind="crm_sync_failed")
    assert len(alerts) == 1
    assert alerts[0].recipient_role == "tech_lead"
    assert alerts[0].payload["attempts"] == 5
    assert alerts[0].payload["contract_id"] == handover.contract_id
    assert alerts[0].payload["permanent"] is False


def test_success_marks_synced_and_does_not_call_crm_twice(client, db):
    crm = crm_module.StubCrmClient()
    handover = _seed_claimed(client, db)

    first = outbox.drain(db, crm, now=BASE)
    assert first.synced == 1

    stored = _handover(db, handover.id)
    assert stored.crm_sync_status == CRM_SYNCED
    assert stored.crm_enterprise_ref
    assert stored.crm_synced_at is not None
    event = _event(db)
    assert event.status == "done"
    assert [row.ok for row in attempts(db)] == [True]

    second = outbox.drain(db, crm, now=BASE + timedelta(minutes=1))
    assert second.processed == 0
    assert len(crm.calls) == 1, "同步成功后再 drain 不得重复调用 CRM"

    payload = crm.calls[0]
    assert payload["external_ref"] == handover.contract_id
    assert payload["contract_no"] == "HT-2026-0001"
    assert payload["plan_move_in_date"] == "2026-09-01"
    assert payload["member_company"]["unified_social_credit_code"] == "91310000MA1FL0XX0X"
    assert payload["contact"]["phone"] == "13800000000"
    assert payload["owner"]["member_manager_id"] == MM_A1
    assert payload["owner"]["member_manager_name"] == "会员经理甲"


def test_transient_failures_then_success(client, db):
    crm = crm_module.StubCrmClient(fail_times=2)
    handover = _seed_claimed(client, db)

    first = outbox.drain(db, crm, now=BASE)
    assert first.retried == 1
    clock = as_utc(_event(db).next_attempt_at)
    assert clock == BASE + timedelta(minutes=1)

    second = outbox.drain(db, crm, now=clock)
    assert second.retried == 1
    clock = as_utc(_event(db).next_attempt_at)
    assert clock == BASE + timedelta(minutes=6)

    third = outbox.drain(db, crm, now=clock)
    assert third.synced == 1
    assert len(crm.calls) == 3
    assert _handover(db, handover.id).crm_sync_status == CRM_SYNCED
    assert [row.ok for row in attempts(db)] == [False, False, True]


def test_permanent_crm_rejection_goes_to_dead_letter_at_once(client, db):
    class RejectingCrm:
        def __init__(self):
            self.calls = []

        def upsert_member_company(self, payload):
            self.calls.append(payload)
            raise crm_module.CrmPermanentError("CRM 拒绝: 422 统一社会信用代码非法")

    rejecting = RejectingCrm()
    handover = _seed_claimed(client, db)

    result = outbox.drain(db, rejecting, now=BASE)

    assert result.failed == 1
    assert len(rejecting.calls) == 1
    assert _handover(db, handover.id).crm_sync_status == CRM_FAILED
    alerts = notifications(db, kind="crm_sync_failed")
    assert len(alerts) == 1
    assert alerts[0].payload["permanent"] is True


def test_second_event_for_same_handover_is_rejected_by_unique_index(client, db):
    """outbox 唯一索引兜底：同一交接单不可能出现两条 crm_upsert 事件。"""
    from sqlalchemy.exc import IntegrityError

    handover = _seed_claimed(client, db)
    db.add(
        HandoverOutbox(
            org_id=handover.org_id,
            site_id=handover.site_id,
            handover_id=handover.id,
            event_type="crm_upsert",
            status="pending",
            payload={},
        )
    )
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
    else:  # pragma: no cover - 索引失效才会走到
        raise AssertionError("唯一索引未生效：允许了第二条同步事件")
