from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.auth import LOGIN_THROTTLE
from app.database import Base, get_db
from app.main import app

USERNAME = "testoperator"
PASSWORD = "test-password"
DEMO_TODAY = "2026-04-15"


@pytest.fixture(autouse=True)
def fixed_demo_today(monkeypatch):
    # Keep public demo deterministic in tests while production uses current Asia/Kolkata date.
    monkeypatch.setenv("CLEAR_DUE_DEMO_TODAY", DEMO_TODAY)


@pytest.fixture()
def client():
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(engine)
    TestSession = sessionmaker(bind=engine, autoflush=False, autocommit=False, expire_on_commit=False)

    def override_get_db():
        db = TestSession()
        try:
            yield db
        finally:
            db.close()

    app.dependency_overrides[get_db] = override_get_db
    LOGIN_THROTTLE.reset("testclient")
    yield TestClient(app)
    app.dependency_overrides.clear()
    LOGIN_THROTTLE.reset("testclient")


def csrf_token(client: TestClient) -> str:
    response = client.get("/api/auth/session")
    assert response.status_code == 200
    token = client.cookies.get("cleardue_csrf")
    assert token
    return token


def sign_in(client: TestClient):
    token = csrf_token(client)
    return client.post(
        "/api/auth/login",
        json={"username": USERNAME, "password": PASSWORD},
        headers={"X-CSRF-Token": token},
    )


def create_real_case(client: TestClient) -> dict:
    token = csrf_token(client)
    login = client.post(
        "/api/auth/login",
        json={"username": USERNAME, "password": PASSWORD},
        headers={"X-CSRF-Token": token},
    )
    assert login.status_code == 200
    payload = {
        "buyer_name": "REAL CONFIDENTIAL BUYER",
        "invoice_number": "REAL-INV-001",
        "invoice_date": "2026-11-18",
        "due_date": "2026-12-02",
        "invoice_amount": 999999,
        "po_number": "REAL-PO-001",
        "po_amount": 999999,
        "invoiced_quantity": 1,
        "ordered_quantity": 1,
        "delivered_quantity": 1,
        "amount_received": 0,
        "notes": "REAL_OPERATOR_ONLY_NOTE",
    }
    response = client.post("/api/cases", json=payload, headers={"X-CSRF-Token": token})
    assert response.status_code == 201
    return response.json()


def test_public_root_serves_demo_workspace(client):
    response = client.get("/")
    assert response.status_code == 200
    assert "text/html" in response.headers.get("content-type", "")
    assert "Demo Environment" in response.text
    assert "Operator Login" in response.text


def test_public_demo_meta_exposes_frozen_reference_date(client):
    response = client.get("/api/demo/meta")
    assert response.status_code == 200
    assert response.json() == {"today": DEMO_TODAY, "timezone": "Asia/Kolkata"}


def test_public_demo_cases_available_without_auth(client):
    response = client.get("/api/demo/cases")
    assert response.status_code == 200
    data = response.json()
    assert isinstance(data, list)
    assert len(data) >= 4
    assert all("buyer_name" in item for item in data)
    assert all(item["outstanding_amount"] >= 0 for item in data)


def test_public_demo_metrics_are_internally_consistent(client):
    data = client.get("/api/demo/cases").json()
    total_outstanding = sum(float(item["outstanding_amount"]) for item in data)
    # Expected from deterministic synthetic cases: 200000 + 85000 + 101000 + 64000 + 0
    assert round(total_outstanding, 2) == 450000.00
    needs_review = [item for item in data if item["status"] == "Needs review"]
    overdue = [item for item in data if item["status"] == "Overdue"]
    paid = [item for item in data if item["status"] == "Paid"]
    assert len(needs_review) >= 2
    assert len(overdue) >= 1
    assert len(paid) >= 1
    # Consistency checks
    mismatch = next(item for item in data if item["invoice_number"] == "INV-1042")
    assert mismatch["invoice_amount"] == 200000
    assert mismatch["po_amount"] == 180000
    assert any(issue["code"] == "AMOUNT_MISMATCH" for issue in mismatch["issues"])
    qty = next(item for item in data if item["invoice_number"] == "INV-1088")
    assert any(issue["code"] == "BILLED_ABOVE_DELIVERED" for issue in qty["issues"])
    missing = next(item for item in data if item["invoice_number"] == "INV-1103")
    assert any(issue["code"] == "DELIVERY_QUANTITY_MISSING" for issue in missing["issues"])
    assert missing["amount_received"] == 25000
    assert missing["outstanding_amount"] == 101000
    # Relative-date behavior (deterministic under frozen demo date)
    assert missing["due_date"] == "2026-04-20"  # due soon / not overdue
    assert mismatch["due_date"] == "2026-03-05"  # overdue

    queue = client.get("/api/demo/action-queue?limit=100").json()
    due_soon = next(item for item in queue if item["case_id"] == 1003)
    assert due_soon["days_overdue"] == 0


def test_public_demo_queue_available_and_consistent(client):
    response = client.get("/api/demo/action-queue?limit=10")
    assert response.status_code == 200
    queue = response.json()
    assert len(queue) >= 3
    # Paid/zero-outstanding case should not be in queue
    assert all(item["outstanding_amount"] > 0 for item in queue)
    assert all(item["priority_score"] >= 0 for item in queue)
    # queue should be sorted by score desc (deterministic)
    scores = [(item["priority_score"], item["days_overdue"], item["outstanding_amount"]) for item in queue]
    assert scores == sorted(scores, key=lambda x: (-x[0], -x[1], -x[2]))


def test_demo_dates_follow_controllable_clock(client, monkeypatch):
    before = client.get("/api/demo/cases").json()
    before_mismatch = next(item for item in before if item["invoice_number"] == "INV-1042")
    assert before_mismatch["due_date"] == "2026-03-05"
    assert before_mismatch["last_reconciled_at"].startswith(DEMO_TODAY)

    monkeypatch.setenv("CLEAR_DUE_DEMO_TODAY", "2026-05-15")
    assert client.get("/api/demo/meta").json()["today"] == "2026-05-15"
    after = client.get("/api/demo/cases").json()
    after_mismatch = next(item for item in after if item["invoice_number"] == "INV-1042")
    after_soon = next(item for item in after if item["invoice_number"] == "INV-1103")
    # Same relative offsets move with the clock; no stale hard-coded due dates.
    assert after_mismatch["due_date"] == "2026-04-04"
    assert after_soon["due_date"] == "2026-05-20"
    assert after_mismatch["last_reconciled_at"].startswith("2026-05-15")

    queue = client.get("/api/demo/action-queue?limit=100").json()
    queue_mismatch = next(item for item in queue if item["case_id"] == 1001)
    assert queue_mismatch["days_overdue"] == 41
    assert queue_mismatch["priority_score"] == 72


def test_public_demo_case_detail_and_draft_available(client):
    case = client.get("/api/demo/cases/1001")
    assert case.status_code == 200
    body = case.json()
    assert body["buyer_name"] == "Acme Retail Pvt. Ltd."
    assert body["issues"]
    assert body["documents"]

    draft = client.get("/api/demo/cases/1001/draft")
    assert draft.status_code == 200
    draft_body = draft.json()
    assert "INV-1042" in draft_body["subject"] or "INV-1042" in draft_body["body"]
    assert "200000" in draft_body["body"].replace(",", "")
    assert draft_body["rationale"]
    assert isinstance(draft_body["findings"], list)


def test_public_demo_document_download_whitelisted_only(client):
    ok = client.get("/api/demo/documents/5001/download")
    assert ok.status_code == 200
    assert "attachment;" in ok.headers.get("content-disposition", "").lower()
    assert "invoice" in ok.text.lower()

    missing = client.get("/api/demo/documents/999999/download")
    assert missing.status_code == 404


def test_demo_endpoints_are_read_only_for_mutations(client):
    token = csrf_token(client)
    headers = {"X-CSRF-Token": token}
    # Demo routes reject mutations even when a valid CSRF token is supplied.
    assert client.post("/api/demo/cases", json={}, headers=headers).status_code == 405
    assert client.post("/api/demo/cases/1001/draft-followup", headers=headers).status_code == 405
    assert client.delete("/api/demo/cases/1001", headers=headers).status_code == 405
    assert client.post("/api/demo/cases/1001/reconcile", headers=headers).status_code == 405


def test_real_api_still_requires_authentication(client):
    assert client.get("/api/cases").status_code == 401
    assert client.get("/api/action-queue").status_code == 401
    assert client.get("/api/cases/1").status_code == 401
    assert client.post("/api/cases", json={}).status_code in {401, 403}


@pytest.mark.parametrize(
    "method,path",
    [
        ("GET", "/api/cases"),
        ("GET", "/api/action-queue"),
        ("POST", "/api/cases"),
        ("GET", "/api/cases/1"),
        ("POST", "/api/cases/1/reconcile"),
        ("POST", "/api/cases/1/documents"),
        ("GET", "/api/documents/1/download"),
        ("POST", "/api/documents/1/extract"),
        ("POST", "/api/documents/1/apply-extraction"),
        ("POST", "/api/cases/1/draft-followup"),
        ("POST", "/api/cases/1/mark-resolved"),
        ("DELETE", "/api/cases/1"),
    ],
)
def test_every_real_operator_api_requires_authentication(client, method, path):
    response = client.request(method, path)
    assert response.status_code == 401
    assert response.json()["detail"] == "Not authenticated"


@pytest.mark.parametrize(
    "method,path",
    [
        ("POST", "/api/demo/meta"),
        ("DELETE", "/api/demo/meta"),
        ("POST", "/api/demo/cases"),
        ("PUT", "/api/demo/cases/1001"),
        ("PATCH", "/api/demo/cases/1001"),
        ("DELETE", "/api/demo/cases/1001"),
        ("POST", "/api/demo/cases/1001/draft"),
        ("POST", "/api/demo/cases/1001/draft-followup"),
        ("POST", "/api/demo/cases/1001/reconcile"),
        ("POST", "/api/demo/action-queue"),
        ("DELETE", "/api/demo/documents/5001/download"),
    ],
)
def test_every_demo_mutation_route_is_blocked(client, method, path):
    token = csrf_token(client)
    response = client.request(method, path, headers={"X-CSRF-Token": token})
    assert response.status_code == 405
    assert response.json() == {"detail": "Method Not Allowed"}
    assert response.headers["allow"] == "GET, HEAD"
    # A blocked mutation must not create or alter synthetic cases.
    assert len(client.get("/api/demo/cases").json()) == 5


@pytest.mark.parametrize("method", ["POST", "PUT", "PATCH", "DELETE"])
@pytest.mark.parametrize(
    "path",
    [
        "/api/demo/",
        "/api/demo/meta",
        "/api/demo/cases",
        "/api/demo/cases/1001",
        "/api/demo/cases/1001/draft",
        "/api/demo/action-queue",
        "/api/demo/documents/5001/download",
    ],
)
def test_demo_mutation_methods_return_405_without_csrf(client, method, path):
    response = client.request(method, path)
    assert response.status_code == 405
    assert response.json() == {"detail": "Method Not Allowed"}
    assert response.headers["allow"] == "GET, HEAD"
    assert len(client.get("/api/demo/cases").json()) == 5


@pytest.mark.parametrize(
    "path",
    [
        "/api/demo/meta",
        "/api/demo/cases",
        "/api/demo/cases/1001",
        "/api/demo/cases/1001/draft",
        "/api/demo/action-queue",
        "/api/demo/documents/5001/download",
    ],
)
def test_demo_routes_still_allow_get_and_head(client, path):
    assert client.get(path).status_code == 200
    assert client.head(path).status_code == 200


@pytest.mark.parametrize(
    "path",
    ["/api/demo", "/api/demox/cases", "/api/demo/../cases", "/api/demo/%2e%2e/cases"],
)
def test_public_prefix_does_not_match_similar_paths(client, path):
    response = client.get(path, follow_redirects=False)
    assert response.status_code in {401, 404, 422}
    assert response.status_code != 200


def test_demo_data_does_not_expose_real_operator_records(client):
    real = create_real_case(client)
    # Public demo endpoints (no auth cookie on a fresh client)
    public = TestClient(app)
    demo_cases = public.get("/api/demo/cases").json()
    serialized = str(demo_cases)
    assert "REAL CONFIDENTIAL BUYER" not in serialized
    assert "REAL-INV-001" not in serialized
    assert "REAL_OPERATOR_ONLY_NOTE" not in serialized
    assert real["id"] not in [item["id"] for item in demo_cases]

    queue = public.get("/api/demo/action-queue?limit=100").json()
    assert "REAL CONFIDENTIAL BUYER" not in str(queue)

    # Real API still blocked anonymously
    assert public.get("/api/cases").status_code == 401


def test_demo_downloads_never_serve_uploaded_operator_documents(client):
    real = create_real_case(client)
    token = csrf_token(client)
    marker = b"REAL_OPERATOR_UPLOAD_MARKER_9F3A\n"
    upload = client.post(
        f"/api/cases/{real['id']}/documents?document_type=invoice",
        files={"file": ("real-operator-upload.txt", marker, "text/plain")},
        headers={"X-CSRF-Token": token},
    )
    assert upload.status_code == 200
    real_doc = upload.json()["documents"][0]

    public = TestClient(app)
    for path in (
        "/api/demo/cases",
        f"/api/demo/cases/{real['id']}",
        "/api/demo/action-queue?limit=100",
    ):
        assert marker.decode("ascii") not in public.get(path).text

    for document_id in {real_doc["id"], 5001, 5004, 5009}:
        response = public.get(f"/api/demo/documents/{document_id}/download")
        if response.status_code == 200:
            assert marker not in response.content
            assert "real-operator-upload.txt" not in response.headers.get("content-disposition", "")

    # The uploaded document itself remains available only with an operator session.
    assert public.get(f"/api/documents/{real_doc['id']}/download").status_code == 401


def test_demo_draft_ui_never_reads_operator_draft_state():
    source = (Path(__file__).resolve().parents[1] / "app" / "static" / "app.js").read_text(encoding="utf-8")
    assert "const existing = isDemoMode ? null : getDraftState();" in source
    assert "if (!isDemoMode) setDraftState({ draft, edited: false" in source


@pytest.mark.parametrize("path", ["/docs", "/redoc", "/openapi.json"])
def test_non_public_documentation_routes_still_require_auth(client, path):
    response = client.get(path, follow_redirects=False)
    assert response.status_code == 303
    assert response.headers["location"] == "/login"


def test_operator_login_still_works_and_real_data_accessible_after_auth(client):
    login = sign_in(client)
    assert login.status_code == 200
    assert client.get("/api/cases").status_code == 200
    assert client.get("/api/action-queue").status_code == 200
    assert client.get("/api/auth/session").json()["authenticated"] is True
