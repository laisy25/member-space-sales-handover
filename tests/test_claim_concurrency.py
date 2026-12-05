"""AC2：两名会员经理并发领取同一交接单，恰好 1 人成功。

用真实 PostgreSQL（行锁是真的）；没有 PG 时这两个用例 skip，
但同一份 CAS 语句在 SQLite 下也有覆盖（tests/test_claim_single_winner_sqlite.py）。
"""

from __future__ import annotations

import os
import threading
import time
from concurrent.futures import ThreadPoolExecutor

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from handover import iam, service
from handover.errors import DomainError
from handover.models import STATUS_CLAIMED, Handover
from tests.support import (
    COMPLETE_PACKAGE,
    MM_A1,
    MM_A2,
    MM_A3,
    create_handover,
    manager_headers,
    outbox_events,
)

TEST_URL = os.environ.get(
    "HANDOVER_TEST_DATABASE_URL", "postgresql+psycopg://postgres@127.0.0.1:5547/handover2496"
)
IS_SQLITE = TEST_URL.startswith("sqlite")


def _build_actor(manager_id: str) -> iam.Actor:
    return iam.Actor(org_id="ORG-DEMO", site_id="SITE-A", user_id=manager_id, role=iam.ROLE_MEMBER_MANAGER)


def _claim_in_thread(engine, manager_id: str, handover_id, barrier: threading.Barrier, hold: float):
    """独立连接、独立事务地领取；hold 用来让赢家在提交前占住行锁。"""
    actor = _build_actor(manager_id)
    with Session(engine, future=True) as session:
        try:
            barrier.wait(timeout=10)
            handover = service.claim(session, actor, handover_id)
            winner = handover.claimed_by
            if hold:
                time.sleep(hold)  # 赢家先不提交，输家必然阻塞在 SELECT ... FOR UPDATE
            session.commit()
            return {"manager": manager_id, "ok": True, "claimed_by": winner}
        except DomainError as exc:
            session.rollback()
            return {
                "manager": manager_id,
                "ok": False,
                "code": exc.code,
                "status_code": exc.status_code,
                "details": exc.details,
            }
        except Exception as exc:  # noqa: BLE001 - 线程里必须把异常带回主线程
            session.rollback()
            return {"manager": manager_id, "ok": False, "error": repr(exc)}


@pytest.mark.skipif(
    IS_SQLITE,
    reason="SQLite 不支持行锁，并发语义交由 CAS 用例覆盖",
)
def test_two_managers_concurrent_claim_exactly_one_succeeds(client, db, engine):
    handover = create_handover(db)
    barrier = threading.Barrier(2)

    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [
            pool.submit(_claim_in_thread, engine, MM_A1, handover.id, barrier, 0.4),
            pool.submit(_claim_in_thread, engine, MM_A2, handover.id, barrier, 0.0),
        ]
        results = [f.result(timeout=30) for f in futures]

    winners = [r for r in results if r.get("ok")]
    losers = [r for r in results if not r.get("ok")]

    assert len(winners) == 1, results
    assert len(losers) == 1, results
    assert losers[0]["status_code"] == 409
    assert losers[0]["code"] == "HANDOVER_ALREADY_CLAIMED"
    assert losers[0]["details"]["claimed_by"] == winners[0]["claimed_by"]

    db.expire_all()
    stored = db.execute(select(Handover).where(Handover.id == handover.id)).scalar_one()
    assert stored.status == STATUS_CLAIMED
    assert stored.claimed_by == winners[0]["claimed_by"]
    assert len(outbox_events(db)) == 1, "并发领取只能产生一条 CRM 同步事件"


@pytest.mark.skipif(
    IS_SQLITE,
    reason="SQLite 不支持行锁，并发语义交由 CAS 用例覆盖",
)
def test_six_managers_hammer_same_handover_single_winner(client, db, engine):
    handover = create_handover(db)
    managers = [MM_A1, MM_A2, MM_A3, MM_A1, MM_A2, MM_A3]
    barrier = threading.Barrier(len(managers))

    with ThreadPoolExecutor(max_workers=len(managers)) as pool:
        futures = [
            pool.submit(_claim_in_thread, engine, manager, handover.id, barrier, 0.0)
            for manager in managers
        ]
        results = [f.result(timeout=30) for f in futures]

    assert not [r for r in results if "error" in r], results
    winners = [r for r in results if r.get("ok")]
    assert len(winners) == 1, results
    for loser in (r for r in results if not r.get("ok")):
        assert loser["status_code"] == 409
        assert loser["code"] == "HANDOVER_ALREADY_CLAIMED"

    db.expire_all()
    stored = db.execute(select(Handover).where(Handover.id == handover.id)).scalar_one()
    assert stored.claimed_by == winners[0]["claimed_by"]
    assert len(outbox_events(db)) == 1


def test_cas_update_prevents_second_writer_even_without_row_lock(client, db, engine):
    """CAS 兜底：直接调用两次 claim，第二次必然 409（模拟行锁失效的环境）。"""
    handover = create_handover(db)

    first = client.post(f"/api/sales/handovers/{handover.id}/claim", headers=manager_headers(MM_A1))
    second = client.post(f"/api/sales/handovers/{handover.id}/claim", headers=manager_headers(MM_A2))

    assert first.status_code == 200
    assert second.status_code == 409
    assert second.json()["code"] == "HANDOVER_ALREADY_CLAIMED"
    assert second.json()["details"]["claimed_by"] == MM_A1
