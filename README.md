# 会员空间平台 · 业务员工作台 v1 · 会员经理交接（S3-SALES-058）

会员经理领取交接、退回补充、签约顾问补资料、会所负责人指定，以及领取成功后经 **outbox
异步同步会员 CRM**。后端 Python 3.11+ / FastAPI / SQLAlchemy 2 / Alembic / PostgreSQL 16，
与客户统一技术约定一致；所有业务表带 `id / org_id / site_id / created_at / created_by /
updated_at / updated_by / deleted_at`（软删除），配置与密钥只从环境变量读取。

本仓库只交付本工单范围，不包含前端页面与小程序端。

## 1. 接口

| 方法 | 路径 | 谁可以调 | 说明 |
|---|---|---|---|
| GET | `/api/sales/handovers?status=` | 会员经理 / 顾问 / 会所负责人 | 按角色收窄数据范围，支持 `status` 过滤、`limit` / `offset` 分页 |
| GET | `/api/sales/handovers/{hid}` | 同上 | 详情；不在自己数据范围内统一 404（不泄露存在性） |
| PATCH | `/api/sales/handovers/{hid}/package` | 签约顾问（本人） | 仅 `pending_claim` / `returned_for_info` 可改；改完立即重算 `missing_fields`；`returned_for_info` 补齐后自动回 `pending_claim` |
| POST | `/api/sales/handovers/{hid}/assign` | 会所负责人（本会所） | 指定目标会员经理（`manager_id`，传 `null` 取消）；指定后只有该经理可领取，但仍需对方自己领取 |
| POST | `/api/sales/handovers/{hid}/claim` | 会员经理（本会所） | `missing_fields` 非空 → 422 `HANDOVER_INCOMPLETE` 并列出缺失项；并发只有 1 人成功，其余 409；成功 → `claimed` + `claimed_by` / `claimed_at` |
| POST | `/api/sales/handovers/{hid}/return` | 领取人（会员经理） | 退回原因 ≥10 字 → `returned_for_info` 并通知签约顾问 |
| POST | `/internal/outbox/drain` | 运维（`X-Internal-Token`） | 手工触发一次 outbox 处理，便于演练与补偿 |

`GET /healthz` 存活探针。OpenAPI：`docs/openapi.json`（`python scripts/export_openapi.py` 重新生成）。

### 状态机

```
pending_claim --claim(资料齐)--> claimed --return(≥10字)--> returned_for_info
      ^                                                          |
      +------------- PATCH /package 补齐 missing_fields ----------+

claimed / returned_for_info --PATCH /package--> 409 PACKAGE_NOT_EDITABLE
returned_for_info --claim--> 409 HANDOVER_NOT_CLAIMABLE（要先补资料）
```

- 「被指定给甲、乙领取」→ 403 `HANDOVER_ASSIGNED_TO_OTHER`（不是 409，避免前端把「不是给你的」误显示成「被抢了」）。
- 并发领取失败方 → 409 `HANDOVER_ALREADY_CLAIMED`，`details.claimed_by` 告诉前端花落谁家。

### 数据范围

| 角色 | 可见范围 |
|---|---|
| 会员经理 `member_manager` | 本会所全部 `pending_claim` + 本人已领取（含退回前的那次领取记录） |
| 顾问 `advisor` | 只看自己签约的合同 |
| 会所负责人 `site_lead` | 本会所全部 |

列表与详情共用同一段 SQL 谓词（`service._scope_predicate`），不存在「列表看不到、详情能打开」的越权缝隙。

## 2. 并发领取怎么保证恰好 1 人成功

1. `SELECT ... FOR UPDATE` 先锁行（PostgreSQL 真实行锁），第二个事务在此排队；
2. 拿到锁后校验状态、指定关系、`missing_fields`；
3. 用 **CAS 更新** 落地：`WHERE id=? AND status='pending_claim' AND claimed_by IS NULL`，
   `rowcount != 1` 即判定被别人抢先，抛 409。

行锁负责「排队」，CAS 负责「就算锁没生效（例如 SQLite 方言忽略 `FOR UPDATE`）也只有 1 个
写入者改到状态」。领取成功与 outbox 事件在**同一个事务**提交，不会出现「已领取但没同步事件」。

## 3. CRM 同步 outbox

- 领取成功 → 写 `handover_outbox`（`event_type=crm_upsert`，`(handover_id, event_type)` 唯一）；
- worker（`handover.outbox.drain`）取到期事件，调 `CrmClient.upsert_member_company(payload)`；
- 失败按 **1、5、30 分钟** 退避（第 4、5 次之间沿用 30 分钟），每次尝试写 `crm_sync_attempts`；
- **累计 5 次失败** → `crm_sync_status=failed`、outbox 转 `failed`（死信），并给技术负责人落
  `notifications(kind=crm_sync_failed)`；CRM 明确 4xx 拒绝（`CrmPermanentError`）直接进死信，不做无意义重试；
- 成功 → `crm_sync_status=synced` + `crm_enterprise_ref` / `crm_synced_at`；
- 幂等两层：outbox 唯一索引（同一单只有一条事件）+ CRM 侧以 `contract_id` 作外部引用 upsert；
  已是 `synced` 的单，残留事件只收敛为 `done`，不再调 CRM；
- 多实例：`FOR UPDATE SKIP LOCKED`，多个 worker 并发 drain 不抢同一条事件；
- 载荷映射：`external_ref=contract_id`、`contract_no`、会员企业（名称/统一社会信用代码/工位数）、
  联系人（姓名/手机号）、会员经理归属、`plan_move_in_date`、`claimed_at`。

## 4. 对接点（依赖工单未就绪时的桩）

| 依赖 | 本单实现 | 生产替换方式 |
|---|---|---|
| **S2-IAM** 身份与数据范围 | `handover/iam.py`：网关注入 `X-Org-Id / X-Site-Id / X-User-Id / X-Role` 四个内部头；会员经理名册用 `MEMBERS` 常量 | 换成 JWT 校验 + 调 S2-IAM `GET /internal/iam/me`；`members_in_site()` 换成一次内部 HTTP 查询（带 30s 缓存），函数签名不变 |
| **S2-CRM** 会员企业 | `handover/crm.py` 的 `StubCrmClient`（可注入 `fail_times` / `latency`） | 配 `CRM_API_BASE_URL` + `CRM_API_TOKEN` 即切到 `HttpCrmClient`，调 `POST /internal/crm/member-companies:upsert`，以 `Idempotency-Key: contract_id` 幂等 |
| 交接单创建 | 本单不提供创建接口，由前置签约工单写入 `sales_handovers` | 前置工单直接插入同名表，状态初始 `pending_claim` |

> CRM 未就绪时：不配 `CRM_API_BASE_URL`，`client_from_env()` 自动使用桩，README 本节即对接点说明。

## 5. 环境变量

| 变量 | 必填 | 默认 | 说明 |
|---|---|---|---|
| `HANDOVER_DATABASE_URL` | 生产必填 | 进程内 SQLite（仅本地） | 例：`postgresql+psycopg://handover:***@127.0.0.1:5432/handover` |
| `CRM_API_BASE_URL` | 否 | 空（用桩） | 配了就走真实 CRM |
| `CRM_API_TOKEN` | 配了 CRM 时必填 | 空 | Bearer 令牌 |
| `CRM_API_TIMEOUT_SECONDS` | 否 | `5` | CRM 调用超时 |
| `OUTBOX_DRAIN_TOKEN` | 否 | 空（即禁用该接口） | `/internal/outbox/drain` 的 `X-Internal-Token` |
| `HANDOVER_AUTO_CREATE` | 否 | 空 | `1` 时启动自动建表（本地/测试）；生产用 Alembic |

## 6. 运行与测试

```bash
# 依赖
pip install -e ".[dev]"

# 建库 + 迁移（PostgreSQL 16）
export HANDOVER_DATABASE_URL="postgresql+psycopg://postgres@127.0.0.1:5432/handover"
python -m alembic upgrade head

# 起服务
uvicorn handover.main:app --host 127.0.0.1 --port 8080

# 测试（默认连本机 5547 的 handover2496 测试库；可用 HANDOVER_TEST_DATABASE_URL 覆盖）
export HANDOVER_TEST_DATABASE_URL="postgresql+psycopg://postgres@127.0.0.1:5547/handover2496"
python -m pytest
```

测试用真实 PostgreSQL 16 跑（行锁是真的）；只有并发用例在 `sqlite` 连接串下会 skip，
其余逻辑用例 SQLite 也能跑。`evidence/tests.txt` 是本机实跑输出。

## 7. 目录

```
handover/          models / service（状态机+数据范围）/ api / outbox / crm / iam / package / schemas
migrations/        Alembic：0001_handover（4 张表 + 索引 + 唯一约束）
tests/             59 个用例：AC1 资料不全、AC2 并发领取、AC3 指定越权、AC4 CRM 五次失败
docs/openapi.json  OpenAPI 3.1 描述（6 个业务接口 + healthz + drain）
scripts/           export_openapi.py
evidence/          tests.txt / migration.txt / smoke.txt
```

## 8. 范围外（不在本单）

- 交接单创建、合同签约流程（前置工单）；
- 会员经理名册维护、角色权限配置（S2-IAM）；
- CRM 企业主数据模型与合并去重（S2-CRM）；
- 通知中心的投递与已读（本单只落 `notifications` 行）；
- 前端工作台页面、小程序端、管理驾驶舱。
