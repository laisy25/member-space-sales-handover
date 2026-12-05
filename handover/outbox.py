"""CRM 同步 outbox 处理器：退避重试、死信、幂等。

语义（与本单验收一致）：
- 领取接口只在事务里写 outbox（`handover_outbox` 一行），同步由本处理器异步完成；
- 每次失败按 1、5、30 分钟退避（第 4、5 次之间沿用 30 分钟），中断由 `next_attempt_at` 决定；
- 累计 5 次失败：`handover.crm_sync_status = failed`，outbox 转 `failed`（死信），
  并给技术负责人落一条站内通知（kind=crm_sync_failed）；
- 成功：`crm_sync_status = synced`，回写 CRM 企业号；
- 幂等：同一交接单只有一条 `crm_upsert` 事件（唯一索引），CRM 侧以 contract_id 二次幂等；
  若交接单已是 synced，处理器只把残留事件标 done，不重复调用 CRM。

多实例：`SELECT ... FOR UPDATE SKIP LOCKED` 让多个 worker 并发 drain 时不会抢同一条事件
（SQLite 方言会忽略该子句，本地单进程演练仍可用）。
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from .crm import CrmClient, CrmError, CrmPermanentError
from .models import (
    CRM_FAILED,
    CRM_SYNCED,
    CrmSyncAttempt,
    Handover,
    HandoverOutbox,
    Notification,
    utcnow,
)

logger = logging.getLogger("handover.outbox")

BACKOFF_MINUTES: tuple[int, ...] = (1, 5, 30, 30)
MAX_ATTEMPTS = 5


@dataclass
class DrainResult:
    processed: int = 0
    synced: int = 0
    retried: int = 0
    failed: int = 0
    skipped: int = 0
    errors: list[str] = field(default_factory=list)

    def as_dict(self) -> dict[str, Any]:
        return {
            "processed": self.processed,
            "synced": self.synced,
            "retried": self.retried,
            "failed": self.failed,
            "skipped": self.skipped,
            "errors": list(self.errors),
        }


def backoff_for(attempts: int) -> timedelta:
    """第 n 次失败后的等待：1、5、30、30 分钟（超出取最后一个）。"""
    index = min(max(attempts, 1), len(BACKOFF_MINUTES)) - 1
    return timedelta(minutes=BACKOFF_MINUTES[index])


def enqueue(session: Session, handover: Handover, payload: dict[str, Any]) -> HandoverOutbox:
    """显式入队（重放 / 人工补偿用）；正常路径由 claim 在同一事务里写入。"""
    event = HandoverOutbox(
        org_id=handover.org_id,
        site_id=handover.site_id,
        handover_id=handover.id,
        event_type="crm_upsert",
        status="pending",
        payload=payload,
        next_attempt_at=utcnow(),
    )
    session.add(event)
    session.flush()
    return event


def drain(
    session: Session,
    crm: CrmClient,
    *,
    now: datetime | None = None,
    limit: int = 50,
    max_attempts: int = MAX_ATTEMPTS,
    commit: bool = True,
) -> DrainResult:
    """处理到期的 outbox 事件。`now` 可注入，测试里用它跳过真实等待。"""
    clock = now or utcnow()
    result = DrainResult()
    rows = session.execute(
        select(HandoverOutbox)
        .where(
            HandoverOutbox.status.in_(("pending", "in_progress")),
            HandoverOutbox.next_attempt_at <= clock,
        )
        .order_by(HandoverOutbox.next_attempt_at, HandoverOutbox.created_at)
        .limit(limit)
        .with_for_update(skip_locked=True)
    ).scalars().all()

    for event in rows:
        result.processed += 1
        handover = session.get(Handover, event.handover_id)
        if handover is None:
            event.status = "skipped"
            event.last_error = "交接单已不存在"
            event.updated_at = clock
            result.skipped += 1
            _commit(session, commit)
            continue
        if handover.crm_sync_status == CRM_SYNCED:
            # 已同步过：残留事件直接收敛，绝不重复建企业
            event.status = "done"
            event.last_error = None
            event.updated_at = clock
            result.skipped += 1
            _commit(session, commit)
            continue

        event.status = "in_progress"
        event.attempts = int(event.attempts or 0) + 1
        attempt_no = event.attempts
        event.updated_at = clock
        try:
            response = crm.upsert_member_company(dict(event.payload or {}))
        except CrmPermanentError as exc:
            _record_attempt(session, event, attempt_no, ok=False, error=str(exc), at=clock)
            _fail(session, event, handover, reason=str(exc), clock=clock, attempt_no=attempt_no,
                  permanent=True)
            result.failed += 1
            result.errors.append(str(exc))
            _commit(session, commit)
            continue
        except CrmError as exc:
            _record_attempt(session, event, attempt_no, ok=False, error=str(exc), at=clock)
            if attempt_no >= max_attempts:
                _fail(session, event, handover, reason=str(exc), clock=clock, attempt_no=attempt_no)
                result.failed += 1
            else:
                event.status = "pending"
                event.next_attempt_at = clock + backoff_for(attempt_no)
                event.last_error = str(exc)
                handover.crm_sync_status = "pending"
                handover.updated_at = clock
                handover.updated_by = "outbox"
                result.retried += 1
            result.errors.append(str(exc))
            _commit(session, commit)
            continue

        _record_attempt(session, event, attempt_no, ok=True, error=None, at=clock)
        event.status = "done"
        event.last_error = None
        event.next_attempt_at = clock
        handover.crm_sync_status = CRM_SYNCED
        handover.crm_enterprise_ref = str(response.get("enterprise_id") or "") or None
        handover.crm_synced_at = clock
        handover.updated_at = clock
        handover.updated_by = "outbox"
        result.synced += 1
        _commit(session, commit)

    return result


def _record_attempt(
    session: Session,
    event: HandoverOutbox,
    attempt_no: int,
    *,
    ok: bool,
    error: str | None,
    at: datetime,
) -> None:
    session.add(
        CrmSyncAttempt(
            outbox_id=event.id,
            handover_id=event.handover_id,
            attempt_no=attempt_no,
            ok=ok,
            error=error,
            attempted_at=at,
        )
    )


def _fail(
    session: Session,
    event: HandoverOutbox,
    handover: Handover,
    *,
    reason: str,
    clock: datetime,
    attempt_no: int,
    permanent: bool = False,
) -> None:
    """第 5 次失败（或 CRM 永久拒绝）：死信 + 置 failed + 通知技术负责人。"""
    event.status = "failed"
    event.last_error = reason
    event.updated_at = clock
    handover.crm_sync_status = CRM_FAILED
    handover.updated_at = clock
    handover.updated_by = "outbox"
    session.add(
        Notification(
            org_id=handover.org_id,
            site_id=handover.site_id,
            handover_id=handover.id,
            kind="crm_sync_failed",
            recipient_role="tech_lead",
            recipient_id=None,
            payload={
                "contract_id": handover.contract_id,
                "attempts": attempt_no,
                "permanent": permanent,
                "last_error": reason,
                "next_action": "检查 CRM 可达性与接口契约后人工重放 outbox 事件",
            },
        )
    )
    logger.warning("CRM 同步失败进入死信 handover=%s attempts=%s reason=%s",
                   handover.id, attempt_no, reason)


def _commit(session: Session, commit: bool) -> None:
    if commit:
        session.commit()


def run_forever(session_factory, crm: CrmClient, *, interval_seconds: float = 15.0) -> None:  # pragma: no cover
    """独立 worker 进程入口（生产由 supervisor 拉起，本单不接 APScheduler）。"""
    import time

    while True:
        with session_factory() as session:
            drain(session, crm)
        time.sleep(interval_seconds)


def next_attempt_at_utc(value: datetime) -> datetime:
    """SQLite 读回来可能是 naive，统一补成 UTC 便于断言。"""
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value
