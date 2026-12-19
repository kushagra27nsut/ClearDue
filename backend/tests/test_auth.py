from __future__ import annotations

import time

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.auth import AuthConfigurationError, LOGIN_THROTTLE, hash_password, load_auth_config, verify_password
from app.database import Base, get_db

USERNAME = "testoperator"
PASSWORD = "test-password"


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

    from app.main import app

    app.dependency_overrides[get_db] = override_get_db
    LOGIN_THROTTLE.reset("testclient")
    # Constructed without a lifespan context so startup never touches the real DB/uploads.
    yield TestClient(app)
    app.dependency_overrides.clear()
    LOGIN_THROTTLE.reset("testclient")


def csrf_token(client: TestClient) -> str:
    response = client.get("/api/auth/session")
    assert response.status_code == 200
    token = client.cookies.get("cleardue_csrf")
    assert token
    return token


def sign_in(client: TestClient, username: str = USERNAME, password: str = PASSWORD):
    token = csrf_token(client)
    response = client.post(
        "/api/auth/login",
        json={"username": username, "password": password},
        headers={"X-CSRF-Token": token},
    )
    return response, token


def case_payload() -> dict:
    return {
        "buyer_name": "Auth Test Buyer",
        "invoice_number": "INV-AUTH-1",
        "invoice_date": "2026-11-18",
        "due_date": "2026-12-02",
        "invoice_amount": 50000,
        "po_number": "PO-AUTH-1",
        "po_amount": 50000,
        "invoiced_quantity": 10,
        "ordered_quantity": 10,
        "delivered_quantity": 10,
        "amount_received": 0,
    }


def test_login_with_valid_credentials(client):
    response, _ = sign_in(client)
    assert response.status_code == 200
    assert response.json()["authenticated"] is True
    assert client.cookies.get("cleardue_session")


def test_login_with_invalid_credentials(client):
    response, _ = sign_in(client, password="wrong-password")
    assert response.status_code == 401
    assert response.json()["detail"] == "Invalid username or password."
    assert client.get("/api/cases").status_code == 401


def test_login_with_invalid_username_is_indistinguishable(client):
    response, _ = sign_in(client, username="someone-else")
    assert response.status_code == 401
    assert response.json()["detail"] == "Invalid username or password."


def test_unauthenticated_receivables_access(client):
    assert client.get("/api/cases").status_code == 401


def test_unauthenticated_action_queue_access(client):
    assert client.get("/api/action-queue").status_code == 401


def test_unauthenticated_document_download(client):
    assert client.get("/api/documents/1/download").status_code == 401


def test_unauthenticated_gemini_extraction(client):
    response = client.post("/api/documents/1/extract")
    assert response.status_code == 401


def test_unauthenticated_case_deletion(client):
    assert client.delete("/api/cases/1").status_code == 401


def test_root_serves_public_demo_workspace(client):
    response = client.get("/", follow_redirects=False)
    assert response.status_code == 200
    assert "text/html" in response.headers.get("content-type", "")
    assert "Demo Environment" in response.text
    assert "Operator Login" in response.text
    assert client.get("/login").status_code == 200


def test_authenticated_access(client):
    response, _ = sign_in(client)
    assert response.status_code == 200
    assert client.get("/api/cases").status_code == 200
    assert client.get("/api/action-queue").status_code == 200
    assert client.get("/").status_code == 200


def test_missing_csrf_token(client):
    assert sign_in(client)[0].status_code == 200
    response = client.post("/api/cases", json=case_payload())
    assert response.status_code == 403
    assert response.json()["detail"] == "CSRF token missing or invalid"


def test_invalid_csrf_token(client):
    assert sign_in(client)[0].status_code == 200
    response = client.post(
        "/api/cases",
        json=case_payload(),
        headers={"X-CSRF-Token": "not-the-cookie-token"},
    )
    assert response.status_code == 403


def test_valid_csrf_token(client):
    _, token = sign_in(client)
    response = client.post(
        "/api/cases",
        json=case_payload(),
        headers={"X-CSRF-Token": token},
    )
    assert response.status_code == 201
    assert response.json()["buyer_name"] == "Auth Test Buyer"


def test_logout_and_session_invalidation(client):
    response, token = sign_in(client)
    assert response.status_code == 200

    logout = client.post("/api/auth/logout", headers={"X-CSRF-Token": token})
    assert logout.status_code == 204
    assert client.get("/api/cases").status_code == 401
    # Root is the public demo workspace; it must remain accessible but session must be unauthenticated.
    root = client.get("/", follow_redirects=False)
    assert root.status_code == 200
    session = client.get("/api/auth/session")
    assert session.status_code == 200
    assert session.json()["authenticated"] is False


def test_session_expiry(client, monkeypatch):
    monkeypatch.setenv("APP_SESSION_MAX_AGE", "1")
    response, _ = sign_in(client)
    assert response.status_code == 200
    assert client.get("/api/cases").status_code == 200
    time.sleep(1.2)
    assert client.get("/api/cases").status_code == 401


def test_login_throttling(client):
    for _ in range(5):
        response, _ = sign_in(client, password="wrong-password")
        assert response.status_code == 401
    throttled, _ = sign_in(client)
    assert throttled.status_code == 429
    assert throttled.headers.get("Retry-After")


def test_production_configuration_rejects_missing_secrets(monkeypatch):
    monkeypatch.setenv("APP_ENV", "production")
    monkeypatch.setenv("APP_SESSION_SECRET", "")
    with pytest.raises(AuthConfigurationError, match="Missing required authentication configuration"):
        load_auth_config()


def test_production_configuration_rejects_weak_secret(monkeypatch):
    monkeypatch.setenv("APP_ENV", "production")
    monkeypatch.setenv("APP_PASSWORD_HASH", hash_password("production-test-password"))
    monkeypatch.setenv("APP_SESSION_SECRET", "short")
    with pytest.raises(AuthConfigurationError, match="at least 32 characters"):
        load_auth_config()


def test_password_hash_is_salted_and_verifiable():
    first = hash_password("example-password")
    second = hash_password("example-password")
    assert first != second
    assert first.startswith("pbkdf2_sha256$")
    assert verify_password("example-password", first)
    assert not verify_password("wrong-password", first)
