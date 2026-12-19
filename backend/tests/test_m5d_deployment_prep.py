from __future__ import annotations

import io
import os
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, text
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.auth import LOGIN_THROTTLE
from app.database import Base, configure_sqlite_engine, ensure_schema_compatibility, get_db, normalize_database_url
from app.models import CaseAction, CaseDocument, ReceivableCase  # noqa: F401
from app.services.storage import LocalStorage, StorageError, StorageNotFoundError, get_storage_for_backend


def make_minimal_pdf(text: str = "Hello") -> bytes:
    stream = f"BT /F1 12 Tf 72 120 Td ({text}) Tj ET".encode("latin-1")
    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 300 200] /Contents 4 0 R /Resources << /Font << /F1 5 0 R >> >> >>",
        b"<< /Length %d >>\nstream\n" % len(stream) + stream + b"\nendstream",
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
    ]
    out = io.BytesIO()
    out.write(b"%PDF-1.4\n%\xe2\xe3\xcf\xd3\n")
    offsets = []
    for i, obj in enumerate(objects, start=1):
        offsets.append(out.tell())
        out.write(f"{i} 0 obj\n".encode())
        out.write(obj)
        out.write(b"\nendobj\n")
    xref = out.tell()
    out.write(f"xref\n0 {len(objects)+1}\n".encode())
    out.write(b"0000000000 65535 f \n")
    for off in offsets:
        out.write(f"{off:010d} 00000 n \n".encode())
    out.write(f"trailer\n<< /Root 1 0 R /Size {len(objects)+1} >>\nstartxref\n{xref}\n%%EOF\n".encode())
    return out.getvalue()


@pytest.fixture()
def client(tmp_path, monkeypatch):
    db_path = tmp_path / "test.db"
    db_url = f"sqlite:///{db_path.as_posix()}"
    engine = create_engine(db_url, connect_args={"check_same_thread": False, "timeout": 5})
    configure_sqlite_engine(engine, db_url)
    Base.metadata.create_all(engine)
    TestSession = sessionmaker(bind=engine, autoflush=False, autocommit=False, expire_on_commit=False)

    def override_get_db():
        db = TestSession()
        try:
            yield db
        finally:
            db.close()

    from app import main

    monkeypatch.setenv("STORAGE_BACKEND", "local")
    monkeypatch.setenv("UPLOAD_DIR", str(tmp_path / "uploads"))
    monkeypatch.setattr(main, "UPLOAD_DIR", tmp_path / "uploads")
    (tmp_path / "uploads").mkdir(parents=True, exist_ok=True)
    app = main.app
    app.dependency_overrides[get_db] = override_get_db
    LOGIN_THROTTLE.reset("testclient")
    yield TestClient(app), main, tmp_path
    app.dependency_overrides.clear()
    LOGIN_THROTTLE.reset("testclient")
    engine.dispose()


def csrf_token(client: TestClient) -> str:
    response = client.get("/api/auth/session")
    assert response.status_code == 200
    token = client.cookies.get("cleardue_csrf")
    assert token
    return token


def sign_in(client: TestClient) -> str:
    token = csrf_token(client)
    response = client.post(
        "/api/auth/login",
        json={"username": "testoperator", "password": "test-password"},
        headers={"X-CSRF-Token": token},
    )
    assert response.status_code == 200
    return token


def case_payload() -> dict:
    return {
        "buyer_name": "Acme Test",
        "invoice_number": "INV-1",
        "invoice_date": "2026-11-18",
        "due_date": "2026-12-02",
        "invoice_amount": 50000,
        "po_number": "PO-1",
        "po_amount": 50000,
        "invoiced_quantity": 10,
        "ordered_quantity": 10,
        "delivered_quantity": 10,
        "amount_received": 0,
    }


def create_case(client: TestClient, token: str) -> int:
    response = client.post("/api/cases", json=case_payload(), headers={"X-CSRF-Token": token})
    assert response.status_code == 201
    return response.json()["id"]


def test_normalize_database_url_sqlite_unchanged():
    assert normalize_database_url("sqlite:///./cleardue.db") == "sqlite:///./cleardue.db"


def test_normalize_database_url_postgres_uses_psycopg_and_ssl():
    url = "postgresql://user:pass@aws-0-ap-south-1.pooler.supabase.com:5432/postgres"
    out = normalize_database_url(url)
    assert out.startswith("postgresql+psycopg://user:pass@aws-0-ap-south-1.pooler.supabase.com:5432/postgres")
    assert "sslmode=require" in out


def test_normalize_database_url_preserves_existing_sslmode():
    url = "postgres://user:pass@db.example.com:5432/postgres?sslmode=verify-full"
    out = normalize_database_url(url)
    assert out.startswith("postgresql+psycopg://")
    assert "sslmode=verify-full" in out
    assert out.count("sslmode=") == 1


def test_normalize_database_url_local_postgres_no_forced_ssl():
    url = "postgresql://user:pass@localhost:5432/cleardue"
    out = normalize_database_url(url)
    assert out.startswith("postgresql+psycopg://")
    assert "sslmode=" not in out


def test_storage_local_mode_save_get_delete(tmp_path):
    storage = LocalStorage(base_dir=tmp_path / "uploads")
    obj = storage.save(content=b"hello", filename="case-1-test.pdf", case_id=1, content_type="application/pdf")
    assert obj.backend == "local"
    assert obj.key.endswith(".pdf")
    assert storage.get_bytes(obj.key) == b"hello"
    storage.delete(obj.key)
    with pytest.raises(StorageNotFoundError):
        storage.get_bytes(obj.key)


def test_get_storage_for_backend_local(monkeypatch, tmp_path):
    monkeypatch.setenv("UPLOAD_DIR", str(tmp_path / "uploads"))
    storage = get_storage_for_backend("local")
    assert storage.backend_name == "local"


def test_get_storage_for_backend_supabase_requires_config(monkeypatch):
    monkeypatch.delenv("SUPABASE_URL", raising=False)
    monkeypatch.delenv("SUPABASE_SERVICE_ROLE_KEY", raising=False)
    monkeypatch.setenv("SUPABASE_BUCKET", "cleardue-documents")
    with pytest.raises(StorageError):
        get_storage_for_backend("supabase")


def test_supabase_storage_upload_download_delete_mocked(monkeypatch):
    monkeypatch.setenv("SUPABASE_URL", "https://example.supabase.co")
    monkeypatch.setenv("SUPABASE_SERVICE_ROLE_KEY", "service-role-secret")
    monkeypatch.setenv("SUPABASE_BUCKET", "cleardue-documents")

    from app.services.storage import SupabaseStorage

    calls = []

    class FakeResponse:
        def __init__(self, status_code=200, content=b"", json_data=None, text=""):
            self.status_code = status_code
            self.content = content
            self._json = json_data
            self.text = text

        def json(self):
            return self._json

    class FakeClient:
        def __init__(self, *args, **kwargs):
            pass

        def __enter__(self):
            return self

        def __exit__(self, exc_type, exc, tb):
            return False

        def request(self, method, url, **kwargs):
            calls.append({"method": method, "url": url, "kwargs": kwargs})
            if method == "POST":
                return FakeResponse(200, json_data={"Key": "ok"})
            if method == "GET":
                return FakeResponse(200, content=b"%PDF-1.4 test")
            if method == "DELETE":
                return FakeResponse(200, json_data=[{}])
            return FakeResponse(500)

    monkeypatch.setattr("app.services.storage.httpx.Client", FakeClient)
    storage = SupabaseStorage()
    obj = storage.save(content=b"%PDF-1.4 test", filename="case-1-x.pdf", case_id=1, content_type="application/pdf")
    assert obj.backend == "supabase"
    assert obj.key.startswith("cases/1/")
    assert storage.get_bytes(obj.key) == b"%PDF-1.4 test"
    storage.delete(obj.key)

    assert any(c["method"] == "POST" and "/storage/v1/object/cleardue-documents/" in c["url"] for c in calls)
    assert any(c["method"] == "GET" for c in calls)
    assert any(c["method"] == "DELETE" for c in calls)
    # Secret key must be sent only as server-side header, never in URL.
    assert all("service-role-secret" not in c["url"] for c in calls)
    auth_headers = [c["kwargs"]["headers"].get("Authorization") for c in calls]
    assert all(h == "Bearer service-role-secret" for h in auth_headers)


def test_supabase_storage_private_error_does_not_leak_secret(monkeypatch):
    monkeypatch.setenv("SUPABASE_URL", "https://example.supabase.co")
    monkeypatch.setenv("SUPABASE_SERVICE_ROLE_KEY", "service-role-secret")
    monkeypatch.setenv("SUPABASE_BUCKET", "cleardue-documents")
    from app.services.storage import SupabaseStorage

    class FakeClient:
        def __init__(self, *args, **kwargs): pass
        def __enter__(self): return self
        def __exit__(self, exc_type, exc, tb): return False
        def request(self, method, url, **kwargs):
            class R:
                status_code = 403
                content = b"denied"
                text = "denied"
            return R()

    monkeypatch.setattr("app.services.storage.httpx.Client", FakeClient)
    storage = SupabaseStorage()
    with pytest.raises(StorageError) as exc:
        storage.get_bytes("cases/1/missing.pdf")
    assert "service-role-secret" not in str(exc.value)


def test_local_schema_compatibility_adds_storage_columns(tmp_path):
    db_path = tmp_path / "legacy.db"
    engine = create_engine(f"sqlite:///{db_path.as_posix()}", connect_args={"check_same_thread": False})
    # Simulate legacy table without storage columns.
    with engine.begin() as conn:
        conn.exec_driver_sql("""
            CREATE TABLE case_documents (
                id INTEGER PRIMARY KEY,
                case_id INTEGER NOT NULL,
                document_type VARCHAR(40) NOT NULL,
                original_filename VARCHAR(255) NOT NULL,
                stored_filename VARCHAR(255) NOT NULL,
                content_type VARCHAR(120),
                size_bytes INTEGER NOT NULL,
                extraction_status VARCHAR(30) NOT NULL DEFAULT 'not_started',
                extraction_data JSON,
                extraction_error TEXT,
                extracted_at DATETIME,
                applied_at DATETIME,
                uploaded_at DATETIME
            )
        """)
        conn.exec_driver_sql("""
            INSERT INTO case_documents (id, case_id, document_type, original_filename, stored_filename, content_type, size_bytes, extraction_status, uploaded_at)
            VALUES (1, 1, 'invoice', 'a.pdf', 'case-1-abc.pdf', 'application/pdf', 10, 'not_started', CURRENT_TIMESTAMP)
        """)
    ensure_schema_compatibility(engine)
    with engine.connect() as conn:
        cols = {row[1] for row in conn.exec_driver_sql("PRAGMA table_info(case_documents)").fetchall()}
        row = conn.exec_driver_sql("SELECT storage_backend, storage_key FROM case_documents WHERE id=1").fetchone()
    assert "storage_backend" in cols
    assert "storage_key" in cols
    assert row[0] == "local"
    assert row[1] == "case-1-abc.pdf"
    engine.dispose()


def test_upload_download_delete_local_storage_via_api(client):
    c, main, tmp_path = client
    token = sign_in(c)
    case_id = create_case(c, token)
    pdf = make_minimal_pdf()
    up = c.post(
        f"/api/cases/{case_id}/documents?document_type=invoice",
        files={"file": ("invoice.pdf", pdf, "application/pdf")},
        headers={"X-CSRF-Token": token},
    )
    assert up.status_code == 200
    doc = up.json()["documents"][-1]
    dl = c.get(f"/api/documents/{doc['id']}/download")
    assert dl.status_code == 200
    assert dl.content == pdf

    # delete case should remove local stored object
    stored_files = list((tmp_path / "uploads").glob("*"))
    assert len(stored_files) == 1
    delete = c.delete(f"/api/cases/{case_id}", headers={"X-CSRF-Token": token})
    assert delete.status_code == 204
    stored_files_after = list((tmp_path / "uploads").glob("*"))
    assert stored_files_after == []


def test_extraction_uses_storage_abstraction(client, monkeypatch):
    c, main, _tmp = client
    token = sign_in(c)
    case_id = create_case(c, token)
    pdf = make_minimal_pdf()
    up = c.post(
        f"/api/cases/{case_id}/documents?document_type=invoice",
        files={"file": ("invoice.pdf", pdf, "application/pdf")},
        headers={"X-CSRF-Token": token},
    )
    doc_id = up.json()["documents"][-1]["id"]

    from app.validation import ExtractionValidation

    captured = {}

    def fake_extract(path, document_type):
        captured["path"] = Path(path)
        captured["exists"] = Path(path).exists()
        captured["suffix"] = Path(path).suffix
        return ExtractionValidation(document_kind="invoice", buyer_name="Acme", invoice_number="INV-1", currency="INR", confidence="medium", warnings=[], uncertain_fields=[])

    monkeypatch.setattr(main, "extract_document_fields", fake_extract)
    ex = c.post(f"/api/documents/{doc_id}/extract", headers={"X-CSRF-Token": token})
    assert ex.status_code == 200
    assert ex.json()["documents"][-1]["extraction_status"] == "ready_for_review"
    assert captured["exists"] is True
    assert captured["suffix"] == ".pdf"


def test_supabase_extraction_uses_temp_file_and_cleans_up(monkeypatch, tmp_path):
    # Directly test storage temp-file context behavior.
    monkeypatch.setenv("SUPABASE_URL", "https://example.supabase.co")
    monkeypatch.setenv("SUPABASE_SERVICE_ROLE_KEY", "service-role-secret")
    monkeypatch.setenv("SUPABASE_BUCKET", "cleardue-documents")
    from app.services.storage import SupabaseStorage

    class FakeResponse:
        def __init__(self, status_code=200, content=b"%PDF-1.4 test"):
            self.status_code = status_code
            self.content = content
            self.text = ""

    class FakeClient:
        def __init__(self, *args, **kwargs): pass
        def __enter__(self): return self
        def __exit__(self, exc_type, exc, tb): return False
        def request(self, method, url, **kwargs):
            return FakeResponse(200, b"%PDF-1.4 temp")

    monkeypatch.setattr("app.services.storage.httpx.Client", FakeClient)
    storage = SupabaseStorage()
    with storage.local_path_for_processing("cases/1/a.pdf", suffix=".pdf") as p:
        assert p.exists()
        assert p.read_bytes() == b"%PDF-1.4 temp"
        temp_path = p
    assert not temp_path.exists()
