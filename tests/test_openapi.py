"""契约自检：OpenAPI 里必须有 6 个交接接口，且 docs/openapi.json 与实际 app 一致。"""

from __future__ import annotations

import json
from pathlib import Path

EXPECTED = {
    "/api/sales/handovers": {"get"},
    "/api/sales/handovers/{hid}": {"get"},
    "/api/sales/handovers/{hid}/package": {"patch"},
    "/api/sales/handovers/{hid}/assign": {"post"},
    "/api/sales/handovers/{hid}/claim": {"post"},
    "/api/sales/handovers/{hid}/return": {"post"},
}


def test_openapi_exposes_all_six_handover_endpoints(client):
    spec = client.get("/openapi.json").json()

    for path, methods in EXPECTED.items():
        assert path in spec["paths"], path
        for method in methods:
            assert method in spec["paths"][path], (path, method)

    # 错误响应模型必须在契约里出现，前端才能生成统一错误处理
    claim = spec["paths"]["/api/sales/handovers/{hid}/claim"]["post"]
    assert "422" in claim["responses"]
    assert claim["responses"]["422"]["content"]["application/json"]["schema"]["$ref"].endswith("/ErrorOut")


def test_openapi_documents_claim_conflict_and_assignment():
    from handover.main import create_app

    spec = create_app().openapi()
    description = spec["info"]["description"]
    assert "outbox" in description
    assert "contract_id" in description


def test_checked_in_openapi_file_matches_app(client):
    spec_path = Path(__file__).resolve().parents[1] / "docs" / "openapi.json"
    assert spec_path.exists(), "docs/openapi.json 缺失，请运行 python scripts/export_openapi.py"

    checked_in = json.loads(spec_path.read_text(encoding="utf-8"))
    runtime = client.get("/openapi.json").json()

    assert sorted(checked_in["paths"]) == sorted(runtime["paths"])
    assert sorted(checked_in["components"]["schemas"]) == sorted(runtime["components"]["schemas"])
    assert checked_in["info"]["title"] == runtime["info"]["title"]
