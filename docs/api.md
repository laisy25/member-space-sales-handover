# 交接接口契约说明（与 `openapi.json` 配套）

Base URL：`/api/sales/handovers`。除 `healthz` 外所有接口都要求内部身份头
`X-Org-Id` / `X-Site-Id` / `X-User-Id` / `X-Role`（S2-IAM 对接点）。

## 统一错误体

```json
{"code": "HANDOVER_INCOMPLETE", "message": "交接资料不完整，请签约顾问补充后再领取",
 "details": {"missing_fields": ["contact_phone"], "missing_labels": ["联系人手机号"]}}
```

| HTTP | code | 触发条件 |
|---|---|---|
| 401 | `UNAUTHENTICATED` | 缺身份头 |
| 403 | `ROLE_NOT_ALLOWED` | 角色不在 `member_manager / advisor / site_lead` |
| 403 | `HANDOVER_ASSIGNED_TO_OTHER` | 已被指定给其他会员经理 |
| 403 | `FORBIDDEN` | 非签约顾问改资料、非领取人退回、跨会所指定 |
| 404 | `NOT_FOUND` | 不存在、已软删、或不在调用者数据范围内 |
| 409 | `HANDOVER_ALREADY_CLAIMED` | 已被领取（含并发失败方），`details.claimed_by` 为赢家 |
| 409 | `HANDOVER_NOT_CLAIMABLE` | 状态为 `returned_for_info`，需先补资料 |
| 409 | `PACKAGE_NOT_EDITABLE` | 已 `claimed`，不允许再改资料 |
| 409 | `CONFLICT` | 其他状态竞争（指定已领取的单、并发改状态） |
| 422 | `HANDOVER_INCOMPLETE` | `missing_fields` 非空时的领取 |
| 422 | `RETURN_REASON_TOO_SHORT` | 退回原因 < 10 字或 > 500 字 |
| 422 | `UNKNOWN_MANAGER` | 指定目标不在本会所在职名册 |
| 422 | `INVALID_FIELD` | 字段格式非法（日期、信用代码、手机号、status 过滤值） |
| 422 | `INVALID_PAYLOAD` | 请求体结构错误（多余字段、类型错误） |

## 示例：并发领取

```http
POST /api/sales/handovers/8f1c.../claim
X-Org-Id: ORG-DEMO
X-Site-Id: SITE-A
X-User-Id: MM-A-001
X-Role: member_manager
```

成功（200）：

```json
{"id": "8f1c...", "status": "claimed", "claimed_by": "MM-A-001",
 "claimed_at": "2026-12-06T01:02:03Z", "crm_sync_status": "pending",
 "missing_fields": [], "version": 4}
```

失败方（409）：

```json
{"code": "HANDOVER_ALREADY_CLAIMED", "message": "交接单已被领取",
 "details": {"claimed_by": "MM-A-001"}}
```

## CRM 同步事件载荷（outbox payload）

```json
{
  "external_ref": "CT-2026-0001",
  "org_id": "ORG-DEMO",
  "site_id": "SITE-A",
  "contract_no": "HT-2026-0001",
  "member_company": {"name": "…", "unified_social_credit_code": "…", "seat_count": "12"},
  "contact": {"name": "…", "phone": "…"},
  "owner": {"member_manager_id": "MM-A-001", "member_manager_name": "会员经理甲"},
  "plan_move_in_date": "2026-09-01",
  "claimed_at": "2026-12-06T01:02:03+00:00"
}
```

`external_ref` 对应 S2-CRM 的外部引用，CRM 侧据此 upsert 会员企业；`plan_move_in_date` 与
`contract_no` 落在会员企业档案上，供后续入驻排期与合同核对使用。
