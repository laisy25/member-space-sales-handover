"""数据库引擎与会话工厂。

连接串只从环境变量读取（配置与密钥不进代码库）：

    HANDOVER_DATABASE_URL=postgresql+psycopg://handover:****@127.0.0.1:5432/handover

本地跑测试时没设该变量则退化为进程内 SQLite（`StaticPool`，单连接），
只用于纯逻辑用例；并发用例在 SQLite 下会自动 skip（见 tests/test_claim_concurrency.py）。
"""

from __future__ import annotations

import os

from sqlalchemy import Engine, create_engine
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker
from sqlalchemy.pool import StaticPool

DEFAULT_SQLITE_URL = "sqlite+pysqlite://"


class Base(DeclarativeBase):
    """所有业务表的公共基类；公共列（id/org_id/site_id/审计）由 models.TimestampMixin 提供。"""


def database_url() -> str:
    return os.environ.get("HANDOVER_DATABASE_URL", DEFAULT_SQLITE_URL)


def make_engine(url: str | None = None) -> Engine:
    target = url or database_url()
    if target.startswith("sqlite"):
        # 进程内 SQLite：必须共用一条连接，否则每个连接看到的是各自独立的空库
        return create_engine(
            target,
            future=True,
            poolclass=StaticPool,
            connect_args={"check_same_thread": False},
        )
    return create_engine(target, future=True, pool_pre_ping=True, pool_size=10, max_overflow=10)


def make_session_factory(engine: Engine) -> sessionmaker[Session]:
    return sessionmaker(bind=engine, expire_on_commit=False, future=True)


_ENGINE: Engine | None = None
_FACTORY: sessionmaker[Session] | None = None


def configure(engine: Engine) -> None:
    """测试与多实例部署时显式绑定引擎。"""
    global _ENGINE, _FACTORY
    _ENGINE = engine
    _FACTORY = make_session_factory(engine)


def get_engine() -> Engine:
    global _ENGINE
    if _ENGINE is None:
        _ENGINE = make_engine()
    return _ENGINE


def session_factory() -> sessionmaker[Session]:
    global _FACTORY
    if _FACTORY is None:
        _FACTORY = make_session_factory(get_engine())
    return _FACTORY


def reset_globals() -> None:
    global _ENGINE, _FACTORY
    _ENGINE = None
    _FACTORY = None


def get_session():
    """FastAPI 依赖：每个请求一个会话，异常时回滚。"""
    session = session_factory()()
    try:
        yield session
    except Exception:
        session.rollback()
        raise
    finally:
        session.close()


def create_all(engine: Engine | None = None) -> None:
    from . import models  # noqa: F401  确保模型注册进 metadata

    Base.metadata.create_all(engine or get_engine())
