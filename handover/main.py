"""应用装配。

    uvicorn handover.main:app --host 127.0.0.1 --port 8080

环境变量（只用环境变量，不落配置文件）：
    HANDOVER_DATABASE_URL   PostgreSQL 连接串
    CRM_API_BASE_URL        配了就走真实 CRM，不配走桩
    CRM_API_TOKEN           CRM 内部令牌
    CRM_API_TIMEOUT_SECONDS 默认 5
    OUTBOX_DRAIN_TOKEN      /internal/outbox/drain 的调用令牌
    HANDOVER_AUTO_CREATE=1  本地/测试自动建表（生产由 Alembic 迁移）
"""

from __future__ import annotations

import logging
import os
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse

from . import db as db_module
from .api import internal_router, router
from .errors import DomainError

logging.basicConfig(level=os.environ.get("LOG_LEVEL", "INFO"))


@asynccontextmanager
async def _lifespan(app: FastAPI):
    if os.environ.get("HANDOVER_AUTO_CREATE") == "1":
        db_module.create_all()
    yield


def create_app() -> FastAPI:
    app = FastAPI(
        title="会员空间平台 · 业务员工作台 v1 · 会员经理交接",
        version="0.1.0",
        description=(
            "会员经理领取 / 退回补充 / 签约顾问补资料 / 会所负责人指定，以及领取后经 outbox "
            "异步同步会员 CRM。身份与数据范围由 S2-IAM 提供（本单以内部头桩住），"
            "CRM 以 contract_id 作为外部引用幂等 upsert。"
        ),
        lifespan=_lifespan,
    )
    app.include_router(router)
    app.include_router(internal_router)

    @app.exception_handler(DomainError)
    async def _domain_error(_: Request, exc: DomainError) -> JSONResponse:
        return JSONResponse(status_code=exc.status_code, content=exc.to_payload())

    @app.exception_handler(RequestValidationError)
    async def _validation_error(_: Request, exc: RequestValidationError) -> JSONResponse:
        # 统一成 {code, message, details}，前端不用为「校验错误」单独写一套解析
        return JSONResponse(
            status_code=422,
            content={
                "code": "INVALID_PAYLOAD",
                "message": "请求参数校验失败",
                "details": {"errors": exc.errors()},
            },
        )

    @app.get("/healthz", tags=["ops"], summary="存活探针")
    def healthz() -> dict[str, str]:
        return {"status": "ok", "version": app.version}

    return app


app = create_app()
