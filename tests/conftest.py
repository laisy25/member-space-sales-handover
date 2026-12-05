"""测试夹具。

默认连本机真实 PostgreSQL 16（`HANDOVER_TEST_DATABASE_URL` 可覆盖）；
没设变量时连本地 5547 端口的测试库 —— 与生产同方言，并发与行锁才是真的。
没有 PG 的环境把变量设成 `sqlite+pysqlite://` 也能跑纯逻辑用例（并发用例会 skip）。
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.orm import Session

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

DEFAULT_TEST_URL = "postgresql+psycopg://postgres@127.0.0.1:5547/handover2496"

_TABLES = ("crm_sync_attempts", "handover_outbox", "notifications", "sales_handovers")


@pytest.fixture(scope="session")
def engine():
    from handover import models  # noqa: F401  注册 metadata
    from handover.db import Base

    url = os.environ.get("HANDOVER_TEST_DATABASE_URL", DEFAULT_TEST_URL)
    eng = create_engine(url, future=True, pool_pre_ping=True)
    Base.metadata.drop_all(eng)
    Base.metadata.create_all(eng)
    yield eng
    Base.metadata.drop_all(eng)
    eng.dispose()


@pytest.fixture(autouse=True)
def clean_db(engine):
    with engine.begin() as conn:
        if engine.dialect.name == "sqlite":
            for table in _TABLES:
                conn.execute(text(f"DELETE FROM {table}"))
        else:
            conn.execute(
                text(
                    "TRUNCATE crm_sync_attempts, handover_outbox, notifications, sales_handovers "
                    "RESTART IDENTITY CASCADE"
                )
            )
    yield


@pytest.fixture()
def db(engine) -> Session:
    from handover import db as db_module

    db_module.configure(engine)
    session = Session(engine, future=True, expire_on_commit=False)
    try:
        yield session
    finally:
        session.close()


@pytest.fixture()
def client(engine):
    from fastapi.testclient import TestClient

    from handover import db as db_module
    from handover.main import create_app

    db_module.configure(engine)
    app = create_app()
    with TestClient(app) as test_client:
        yield test_client
    db_module.reset_globals()


@pytest.fixture()
def pg(engine) -> bool:
    return engine.dialect.name == "postgresql"
