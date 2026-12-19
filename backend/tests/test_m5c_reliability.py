from __future__ import annotations

import io
import os
import sqlite3
import zipfile
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, text
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.auth import LOGIN_THROTTLE
from app.database import Base, apply_sqlite_pragmas, configure_sqlite_engine, get_db
from app.models import CaseAction, CaseDocument, ReceivableCase  # noqa: F401 - register tables
from app.validation import sanitize_filename, validate_extraction_payload

USERNAME = "testoperator"
PASSWORD = "test-password"


def make_minimal_pdf(text: str = "Hello") -> bytes:
    # Minimal well-formed single-page PDF for upload/content validation tests.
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


def make_docx_bytes() -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("[Content_Types].xml", "<Types/>")
        z.writestr("word/document.xml", "<document/>")
    return buf.getvalue()


def make_xlsx_bytes() -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("[Content_Types].xml", "<Types/>")
        z.writestr("xl/workbook.xml", "<workbook/>")
    return buf.getvalue()


@pytest.fixture()
def client(tmp_path, monkeypatch):
    db_path = tmp_path / "test.db"
    engine = create_engine(
        f"sqlite:///{db_path.as_posix()}",
        connect_args={"check_same_thread": False, "timeout": 5},
    )
    configure_sqlite_engine(engine, f"sqlite:///{db_path.as_posix()}")
    Base.metadata.create_all(engine)
    TestSession = sessionmaker(bind=engine, autoflush=False, autocommit=False, expire_on_commit=False)

    def override_get_db():
        db = TestSession()
        try:
            yield db
        finally:
            db.close()

    from app import main

    monkeypatch.setattr(main, "UPLOAD_DIR", tmp_path / "uploads")
    (tmp_path / "uploads").mkdir(parents=True, exist_ok=True)
    app = main.app
    app.dependency_overrides[get_db] = override_get_db
    LOGIN_THROTTLE.reset("testclient")
    yield TestClient(app), main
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
        json={"username": USERNAME, "password": PASSWORD},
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


def test_upload_rejects_oversized_file(client):
    c, main = client
    token = sign_in(c)
    case_id = create_case(c, token)
    too_big = b"a" * (main.MAX_UPLOAD_BYTES + 1)
    response = c.post(
        f"/api/cases/{case_id}/documents?document_type=other",
        files={"file": ("big.txt", too_big, "text/plain")},
        headers={"X-CSRF-Token": token},
    )
    assert response.status_code == 413


def test_upload_rejects_mismatched_extension_and_content(client):
    c, _ = client
    token = sign_in(c)
    case_id = create_case(c, token)
    response = c.post(
        f"/api/cases/{case_id}/documents?document_type=invoice",
        files={"file": ("invoice.pdf", b"not a pdf", "application/pdf")},
        headers={"X-CSRF-Token": token},
    )
    assert response.status_code == 400
    assert "not a valid PDF" in response.json()["detail"]


def test_upload_rejects_malformed_pdf(client):
    c, _ = client
    token = sign_in(c)
    case_id = create_case(c, token)
    response = c.post(
        f"/api/cases/{case_id}/documents?document_type=invoice",
        files={"file": ("broken.pdf", b"%PDF-1.4\nbroken", "application/pdf")},
        headers={"X-CSRF-Token": token},
    )
    assert response.status_code == 400


def test_upload_rejects_malformed_docx_archive(client):
    c, _ = client
    token = sign_in(c)
    case_id = create_case(c, token)
    bad_docx = b"PK\x03\x04garbage-not-a-real-docx"
    response = c.post(
        f"/api/cases/{case_id}/documents?document_type=invoice",
        files={"file": ("bad.docx", bad_docx, "application/vnd.openxmlformats-officedocument.wordprocessingml.document")},
        headers={"X-CSRF-Token": token},
    )
    assert response.status_code == 400


def test_upload_rejects_docx_with_unsafe_zip_path(client):
    c, _ = client
    token = sign_in(c)
    case_id = create_case(c, token)
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("[Content_Types].xml", "<Types/>")
        z.writestr("word/document.xml", "<document/>")
        z.writestr("../evil.txt", "pwned")
    response = c.post(
        f"/api/cases/{case_id}/documents?document_type=invoice",
        files={"file": ("evil.docx", buf.getvalue(), "application/octet-stream")},
        headers={"X-CSRF-Token": token},
    )
    assert response.status_code == 400
    assert "unsafe archive path" in response.json()["detail"]


def test_upload_rejects_oversized_xlsx_entry(client):
    c, _ = client
    token = sign_in(c)
    case_id = create_case(c, token)
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as z:
        z.writestr("[Content_Types].xml", "<Types/>")
        z.writestr("xl/workbook.xml", "<workbook/>")
        # Highly compressible payload keeps upload under 15 MB but expands beyond the
        # per-entry safety limit during validation.
        z.writestr("xl/big.xml", b"A" * (21 * 1024 * 1024))
    payload = buf.getvalue()
    assert len(payload) <= 15 * 1024 * 1024
    response = c.post(
        f"/api/cases/{case_id}/documents?document_type=invoice",
        files={"file": ("big.xlsx", payload, "application/octet-stream")},
        headers={"X-CSRF-Token": token},
    )
    assert response.status_code == 400


def test_filename_sanitization_and_safe_download(client):
    c, _ = client
    token = sign_in(c)
    case_id = create_case(c, token)
    pdf = make_minimal_pdf()
    response = c.post(
        f"/api/cases/{case_id}/documents?document_type=invoice",
        files={"file": ("../../evil\r\nname.pdf", pdf, "application/pdf")},
        headers={"X-CSRF-Token": token},
    )
    assert response.status_code == 200
    doc = response.json()["documents"][0]
    assert ".." not in doc["original_filename"]
    assert "/" not in doc["original_filename"]
    assert "\\" not in doc["original_filename"]

    download = c.get(f"/api/documents/{doc['id']}/download")
    assert download.status_code == 200
    assert download.headers["content-type"].startswith("application/pdf")
    assert "attachment;" in download.headers.get("content-disposition", "")
    assert download.headers.get("x-content-type-options") == "nosniff"


def test_extracted_financial_values_outside_bounds_rejected():
    with pytest.raises(Exception):
        validate_extraction_payload({"invoice_total": 10 ** 30, "currency": "INR"})


def test_negative_and_nonfinite_values_rejected():
    with pytest.raises(Exception):
        validate_extraction_payload({"invoice_total": -1, "currency": "INR"})
    with pytest.raises(Exception):
        validate_extraction_payload({"quantity": float("inf")})
    with pytest.raises(Exception):
        validate_extraction_payload({"quantity": float("nan")})


def test_sqlite_foreign_keys_enforced(tmp_path):
    db_path = tmp_path / "fk.db"
    engine = create_engine(f"sqlite:///{db_path.as_posix()}", connect_args={"check_same_thread": False})
    configure_sqlite_engine(engine, f"sqlite:///{db_path.as_posix()}")
    Base.metadata.create_all(engine)
    with engine.begin() as conn:
        with pytest.raises(Exception):
            conn.execute(text(
                "INSERT INTO case_documents (case_id, document_type, original_filename, stored_filename, content_type, size_bytes, extraction_status, uploaded_at) "
                "VALUES (9999, 'invoice', 'x.pdf', 'x.pdf', 'application/pdf', 1, 'not_started', CURRENT_TIMESTAMP)"
            ))
    engine.dispose()


def test_sqlite_wal_config_for_file_db(tmp_path):
    db_path = tmp_path / "wal.db"
    conn = sqlite3.connect(db_path)
    try:
        apply_sqlite_pragmas(conn, f"sqlite:///{db_path.as_posix()}")
        mode = conn.execute("PRAGMA journal_mode").fetchone()[0]
        fk = conn.execute("PRAGMA foreign_keys").fetchone()[0]
        timeout = conn.execute("PRAGMA busy_timeout").fetchone()[0]
        assert mode.lower() == "wal"
        assert fk == 1
        assert timeout == 5000
    finally:
        conn.close()


def test_sqlite_memory_compatible(tmp_path):
    conn = sqlite3.connect(":memory:")
    try:
        apply_sqlite_pragmas(conn, "sqlite:///:memory:")
        fk = conn.execute("PRAGMA foreign_keys").fetchone()[0]
        assert fk == 1
    finally:
        conn.close()


def test_empty_production_db_does_not_seed_demo_data(tmp_path, monkeypatch):
    db_path = tmp_path / "prod.db"
    engine = create_engine(f"sqlite:///{db_path.as_posix()}", connect_args={"check_same_thread": False})
    configure_sqlite_engine(engine, f"sqlite:///{db_path.as_posix()}")
    TestSession = sessionmaker(bind=engine, autoflush=False, autocommit=False, expire_on_commit=False)

    from app import main

    monkeypatch.setattr(main, "engine", engine)
    monkeypatch.setattr(main, "SessionLocal", TestSession)
    monkeypatch.setenv("APP_ENV", "production")
    monkeypatch.setenv("APP_SEED_DEMO_DATA", "true")

    main.startup()

    with TestSession() as db:
        count = db.scalar(text("SELECT COUNT(*) FROM receivable_cases"))
    assert count == 0
    engine.dispose()


def test_development_demo_seeding_remains_functional(tmp_path, monkeypatch):
    db_path = tmp_path / "dev.db"
    engine = create_engine(f"sqlite:///{db_path.as_posix()}", connect_args={"check_same_thread": False})
    configure_sqlite_engine(engine, f"sqlite:///{db_path.as_posix()}")
    TestSession = sessionmaker(bind=engine, autoflush=False, autocommit=False, expire_on_commit=False)

    from app import main

    monkeypatch.setattr(main, "engine", engine)
    monkeypatch.setattr(main, "SessionLocal", TestSession)
    monkeypatch.setenv("APP_ENV", "development")
    monkeypatch.delenv("APP_SEED_DEMO_DATA", raising=False)

    main.startup()

    with TestSession() as db:
        count = db.scalar(text("SELECT COUNT(*) FROM receivable_cases"))
    assert count > 0
    engine.dispose()


def test_backup_creation_and_verification(tmp_path):
    db_path = tmp_path / "cleardue.db"
    uploads = tmp_path / "uploads"
    uploads.mkdir()
    (uploads / "sample.txt").write_text("hello", encoding="utf-8")

    conn = sqlite3.connect(db_path)
    conn.execute("CREATE TABLE t(id INTEGER PRIMARY KEY, name TEXT)")
    conn.execute("INSERT INTO t(name) VALUES ('ok')")
    conn.commit()
    conn.close()

    from scripts import backup_cleardue

    out_dir = tmp_path / "backups"
    db_backup = out_dir / "snapshot.db"
    backup_cleardue.backup_sqlite_db(db_path, db_backup)
    copied = backup_cleardue.copy_uploads(uploads, out_dir / "uploads")
    backup_cleardue.verify_backup(db_backup)

    assert db_backup.exists()
    assert copied == 1
    assert (out_dir / "uploads" / "sample.txt").read_text(encoding="utf-8") == "hello"

    check = sqlite3.connect(db_backup)
    try:
        row = check.execute("SELECT name FROM t").fetchone()
        assert row[0] == "ok"
    finally:
        check.close()


def test_database_readiness_success(client):
    c, _ = client
    response = c.get("/api/ready")
    assert response.status_code == 200
    assert response.json()["status"] == "ready"


def test_database_readiness_failure(client, monkeypatch):
    c, main = client
    monkeypatch.setattr(main, "check_database_ready", lambda: False)
    response = c.get("/api/ready")
    assert response.status_code == 503
    assert response.json()["status"] == "not_ready"


def test_security_response_headers(client):
    c, _ = client
    response = c.get("/api/health")
    assert response.status_code == 200
    assert response.headers["x-content-type-options"] == "nosniff"
    assert response.headers["referrer-policy"] == "no-referrer"
    assert response.headers["x-frame-options"] == "DENY"
    assert "frame-ancestors 'none'" in response.headers["content-security-policy"]
    assert "default-src 'self'" in response.headers["content-security-policy"]


def test_existing_authenticated_document_workflow_still_works(client):
    c, _ = client
    token = sign_in(c)
    case_id = create_case(c, token)
    pdf = make_minimal_pdf()
    upload = c.post(
        f"/api/cases/{case_id}/documents?document_type=invoice",
        files={"file": ("invoice.pdf", pdf, "application/pdf")},
        headers={"X-CSRF-Token": token},
    )
    assert upload.status_code == 200
    body = upload.json()
    assert len(body["documents"]) == 1
    doc_id = body["documents"][0]["id"]
    assert body["documents"][0]["content_type"] == "application/pdf"

    download = c.get(f"/api/documents/{doc_id}/download")
    assert download.status_code == 200
    assert download.content.startswith(b"%PDF-")
