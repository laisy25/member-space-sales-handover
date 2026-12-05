"""会员空间平台 · 业务员工作台 v1：会员经理交接（handover）服务。

本包只负责一个工单范围：
    GET    /api/sales/handovers
    GET    /api/sales/handovers/{hid}
    PATCH  /api/sales/handovers/{hid}/package
    POST   /api/sales/handovers/{hid}/assign
    POST   /api/sales/handovers/{hid}/claim
    POST   /api/sales/handovers/{hid}/return
    POST   /internal/outbox/drain        （运维触发 CRM 同步 outbox，非对外业务接口）

依赖的 S2-CRM / S2-IAM 均以桩实现，对接点写在 README「对接点」一节。
"""

__version__ = "0.1.0"
