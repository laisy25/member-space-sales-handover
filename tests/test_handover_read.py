"""列表与详情的数据范围：会员经理 / 顾问 / 会所负责人三种视角。"""

from __future__ import annotations

from handover.models import STATUS_CLAIMED, STATUS_PENDING_CLAIM, STATUS_RETURNED_FOR_INFO
from tests.support import (
    ADVISOR_A,
    ADVISOR_B,
    MM_A1,
    MM_A2,
    SITE_A,
    SITE_B,
    advisor_headers,
    create_handover,
    lead_headers,
    manager_headers,
)


def _seed(db):
    pending_a = create_handover(db, contract_id="CT-A-PENDING")
    claimed_a_by_me = create_handover(
        db, contract_id="CT-A-MINE", status=STATUS_CLAIMED, claimed_by=MM_A1
    )
    claimed_a_by_other = create_handover(
        db, contract_id="CT-A-OTHER", status=STATUS_CLAIMED, claimed_by=MM_A2
    )
    returned_a = create_handover(
        db, contract_id="CT-A-RETURNED", status=STATUS_RETURNED_FOR_INFO
    )
    pending_b = create_handover(db, contract_id="CT-B-PENDING", site_id=SITE_B, advisor_id=ADVISOR_B)
    return pending_a, claimed_a_by_me, claimed_a_by_other, returned_a, pending_b


def _contract_ids(resp) -> set[str]:
    return {item["contract_id"] for item in resp.json()["items"]}


def test_member_manager_sees_pending_and_own_claimed(client, db):
    _seed(db)

    resp = client.get("/api/sales/handovers", headers=manager_headers(MM_A1))

    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["total"] == 2
    assert _contract_ids(resp) == {"CT-A-PENDING", "CT-A-MINE"}
    assert all(item["site_id"] == SITE_A for item in body["items"])


def test_member_manager_status_filter(client, db):
    _seed(db)

    pending = client.get("/api/sales/handovers?status=pending_claim", headers=manager_headers(MM_A1))
    claimed = client.get("/api/sales/handovers?status=claimed", headers=manager_headers(MM_A1))

    assert _contract_ids(pending) == {"CT-A-PENDING"}
    assert _contract_ids(claimed) == {"CT-A-MINE"}


def test_member_manager_cannot_see_returned_for_info_of_others(client, db):
    _seed(db)

    resp = client.get("/api/sales/handovers?status=returned_for_info", headers=manager_headers(MM_A1))

    assert resp.status_code == 200
    assert resp.json()["total"] == 0


def test_advisor_sees_only_own_signed_contracts(client, db):
    _seed(db)

    resp = client.get("/api/sales/handovers", headers=advisor_headers(ADVISOR_A))

    assert resp.status_code == 200
    assert resp.json()["total"] == 4
    assert "CT-B-PENDING" not in _contract_ids(resp)


def test_site_lead_sees_whole_site(client, db):
    _seed(db)

    resp = client.get("/api/sales/handovers", headers=lead_headers())

    assert resp.status_code == 200
    assert resp.json()["total"] == 4
    assert "CT-B-PENDING" not in _contract_ids(resp)


def test_invalid_status_filter_returns_422(client, db):
    _seed(db)

    resp = client.get("/api/sales/handovers?status=done", headers=lead_headers())

    assert resp.status_code == 422
    assert resp.json()["code"] == "INVALID_FIELD"
    assert resp.json()["details"]["allowed"] == [
        STATUS_PENDING_CLAIM,
        STATUS_CLAIMED,
        STATUS_RETURNED_FOR_INFO,
    ]


def test_pagination(client, db):
    for index in range(5):
        create_handover(db, contract_id=f"CT-PAGE-{index}")

    first = client.get("/api/sales/handovers?limit=2&offset=0", headers=lead_headers())
    second = client.get("/api/sales/handovers?limit=2&offset=2", headers=lead_headers())

    assert first.json()["total"] == 5
    assert len(first.json()["items"]) == 2
    assert len(second.json()["items"]) == 2
    assert {i["id"] for i in first.json()["items"]} & {i["id"] for i in second.json()["items"]} == set()


def test_detail_of_other_site_returns_404(client, db):
    _seed(db)
    other = create_handover(db, contract_id="CT-B-ONLY", site_id=SITE_B, advisor_id=ADVISOR_B)

    resp = client.get(f"/api/sales/handovers/{other.id}", headers=lead_headers())

    assert resp.status_code == 404
    assert resp.json()["code"] == "NOT_FOUND"


def test_detail_of_other_advisors_contract_returns_404(client, db):
    handover = create_handover(db, contract_id="CT-A-ADVISOR-A")

    resp = client.get(f"/api/sales/handovers/{handover.id}", headers=advisor_headers(ADVISOR_B))

    assert resp.status_code == 404


def test_detail_of_unknown_uuid_returns_404(client, db):
    resp = client.get(
        "/api/sales/handovers/00000000-0000-0000-0000-000000000000", headers=lead_headers()
    )

    assert resp.status_code == 404
    assert resp.json()["code"] == "NOT_FOUND"


def test_missing_identity_headers_returns_401(client, db):
    resp = client.get("/api/sales/handovers")

    assert resp.status_code == 401
    assert resp.json()["code"] == "UNAUTHENTICATED"


def test_unknown_role_returns_403(client, db):
    resp = client.get(
        "/api/sales/handovers",
        headers={"X-Org-Id": "ORG-DEMO", "X-Site-Id": SITE_A, "X-User-Id": "X-1", "X-Role": "ops"},
    )

    assert resp.status_code == 403
    assert resp.json()["code"] == "ROLE_NOT_ALLOWED"


def test_soft_deleted_handover_is_hidden(client, db):
    from handover.models import utcnow

    handover = create_handover(db, contract_id="CT-SOFT-DELETED")
    handover.deleted_at = utcnow()
    db.commit()

    resp = client.get(f"/api/sales/handovers/{handover.id}", headers=lead_headers())
    listing = client.get("/api/sales/handovers", headers=lead_headers())

    assert resp.status_code == 404
    assert listing.json()["total"] == 0
