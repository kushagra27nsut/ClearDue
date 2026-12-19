from __future__ import annotations

import logging
import os
import secrets
import time
import uuid
from datetime import date, datetime, timezone
from pathlib import Path

from dotenv import load_dotenv

PROJECT_ROOT_FOR_ENV = Path(__file__).resolve().parents[2]
load_dotenv(PROJECT_ROOT_FOR_ENV / ".env")

from fastapi import Depends, FastAPI, File, HTTPException, Request, UploadFile
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from starlette.exceptions import HTTPException as StarletteHTTPException
from sqlalchemy import select, func
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session, selectinload

from .auth import (
    AuthConfigurationError,
    LOGIN_THROTTLE,
    SecureSessionMiddleware,
    SecurityMiddleware,
    client_key,
    credentials_match,
    ensure_csrf_cookie,
    is_production,
    load_auth_config,
    session_is_authenticated,
)
from .database import (
    Base,
    PROJECT_ROOT,
    SessionLocal,
    check_database_ready,
    ensure_sqlite_schema_compatibility,
    engine,
    get_db,
)
from .demo_data import (
    demo_today,
    get_demo_case,
    get_demo_document_file,
    get_demo_draft,
    get_demo_queue,
    list_demo_cases,
)
from .models import CaseAction, CaseDocument, ReceivableCase
from .schemas import ActionQueueItemOut, CaseCreate, CaseOut, DraftOut
from .services.reconciliation import build_followup_draft, reconcile_case
from .services.prioritization import build_action_queue
from .services.document_intelligence import (
    DocumentExtractionError,
    DocumentIntelligenceUnavailable,
    apply_extraction_to_case,
    extract_document_fields,
)
from .services.storage import StorageError, StorageNotFoundError, get_storage, get_storage_for_backend, storage_backend_name
from .validation import (
    ALLOWED_EXTENSIONS,
    ValidationError,
    sanitize_filename,
    trusted_content_type_for_suffix,
    validate_extraction_payload,
    validate_upload_content,
)


APP_DIR = Path(__file__).resolve().parent
STATIC_DIR = APP_DIR / "static"
MAX_UPLOAD_BYTES = 15 * 1024 * 1024
DOCUMENT_TYPES = {"invoice", "purchase_order", "delivery_proof", "other"}
STORAGE_BACKEND = storage_backend_name()
UPLOAD_DIR = Path(os.getenv("UPLOAD_DIR", str(PROJECT_ROOT / "uploads")))
if not UPLOAD_DIR.is_absolute():
    UPLOAD_DIR = (PROJECT_ROOT / UPLOAD_DIR).resolve()
if STORAGE_BACKEND == "local":
    UPLOAD_DIR.mkdir(parents=True, exist_ok=True)

logger = logging.getLogger("cleardue")
if not logging.getLogger().handlers:
    logging.basicConfig(
        level=os.getenv("LOG_LEVEL", "INFO").upper(),
        format="%(asctime)s %(levelname)s %(name)s %(message)s",
    )


def _env_bool(name: str, default: bool) -> bool:
    raw = os.getenv(name)
    if raw is None:
        return default
    return raw.strip().lower() in {"1", "true", "yes", "on"}


def demo_seeding_enabled() -> bool:
    # Local development may seed synthetic demo data on first run.
    # Production never auto-seeds, even if the variable is set.
    default = not is_production()
    enabled = _env_bool("APP_SEED_DEMO_DATA", default)
    if is_production():
        return False
    return enabled

try:
    AUTH_CONFIG = load_auth_config()
except AuthConfigurationError as exc:
    raise RuntimeError(str(exc)) from exc

PRODUCTION = is_production()

app = FastAPI(
    title="ClearDue API",
    version="0.2.0",
    description="Receivables reconciliation and resolution MVP",
    docs_url=None if PRODUCTION else "/docs",
    redoc_url=None if PRODUCTION else "/redoc",
    openapi_url=None if PRODUCTION else "/openapi.json",
)
app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")

# Order matters: SecureSessionMiddleware is added last so it wraps
# SecurityMiddleware and populates request.session before the security checks run.
app.add_middleware(SecurityMiddleware, config=AUTH_CONFIG)
app.add_middleware(
    SecureSessionMiddleware,
    secret_key=AUTH_CONFIG.session_secret,
    max_age=AUTH_CONFIG.session_max_age,
    https_only=PRODUCTION,
)


@app.middleware("http")
async def add_security_headers_and_request_context(request: Request, call_next):
    request_id = request.headers.get("X-Request-ID") or uuid.uuid4().hex
    request.state.request_id = request_id
    start = time.perf_counter()
    try:
        response = await call_next(request)
    except Exception:
        duration_ms = round((time.perf_counter() - start) * 1000, 1)
        logger.exception(
            "request_failed request_id=%s method=%s path=%s duration_ms=%s",
            request_id,
            request.method,
            request.url.path,
            duration_ms,
        )
        raise
    duration_ms = round((time.perf_counter() - start) * 1000, 1)
    response.headers["X-Request-ID"] = request_id
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["Referrer-Policy"] = "no-referrer"
    response.headers["X-Frame-Options"] = "DENY"
    response.headers["Permissions-Policy"] = "camera=(), microphone=(), geolocation=()"
    response.headers["Content-Security-Policy"] = (
        "default-src 'self'; "
        "base-uri 'self'; "
        "frame-ancestors 'none'; "
        "form-action 'self'; "
        "object-src 'none'; "
        "img-src 'self' data: blob:; "
        "style-src 'self' https://fonts.googleapis.com; "
        "font-src 'self' https://fonts.gstatic.com data:; "
        "script-src 'self'; "
        "connect-src 'self'"
    )
    if request.url.scheme == "https":
        response.headers["Strict-Transport-Security"] = "max-age=31536000; includeSubDomains"
    logger.info(
        "request_complete request_id=%s method=%s path=%s status=%s duration_ms=%s",
        request_id,
        request.method,
        request.url.path,
        response.status_code,
        duration_ms,
    )
    return response


@app.exception_handler(HTTPException)
async def http_exception_handler(request: Request, exc: HTTPException):
    logger.warning(
        "http_error request_id=%s method=%s path=%s status=%s",
        getattr(request.state, "request_id", "-"),
        request.method,
        request.url.path,
        exc.status_code,
    )
    detail = exc.detail
    if exc.status_code >= 500 and PRODUCTION:
        detail = "An internal error occurred."
    return JSONResponse({"detail": detail}, status_code=exc.status_code, headers=exc.headers)


@app.exception_handler(StarletteHTTPException)
async def starlette_http_exception_handler(request: Request, exc: StarletteHTTPException):
    logger.warning(
        "http_error request_id=%s method=%s path=%s status=%s",
        getattr(request.state, "request_id", "-"),
        request.method,
        request.url.path,
        exc.status_code,
    )
    detail = exc.detail
    if exc.status_code >= 500 and PRODUCTION:
        detail = "An internal error occurred."
    return JSONResponse({"detail": detail}, status_code=exc.status_code, headers=getattr(exc, "headers", None))


@app.exception_handler(RequestValidationError)
async def validation_exception_handler(request: Request, exc: RequestValidationError):
    logger.warning(
        "validation_error request_id=%s method=%s path=%s",
        getattr(request.state, "request_id", "-"),
        request.method,
        request.url.path,
    )
    # Keep useful field-level details in development; avoid echoing raw values in production.
    if PRODUCTION:
        return JSONResponse({"detail": "Invalid request data."}, status_code=422)
    return JSONResponse({"detail": exc.errors()}, status_code=422)


@app.exception_handler(SQLAlchemyError)
async def sqlalchemy_exception_handler(request: Request, exc: SQLAlchemyError):
    logger.exception(
        "database_error request_id=%s method=%s path=%s",
        getattr(request.state, "request_id", "-"),
        request.method,
        request.url.path,
    )
    detail = str(exc) if not PRODUCTION else "A database error occurred."
    return JSONResponse({"detail": detail}, status_code=500)


@app.exception_handler(Exception)
async def unhandled_exception_handler(request: Request, exc: Exception):
    logger.exception(
        "unhandled_error request_id=%s method=%s path=%s",
        getattr(request.state, "request_id", "-"),
        request.method,
        request.url.path,
    )
    detail = str(exc) if not PRODUCTION else "An internal error occurred."
    return JSONResponse({"detail": detail}, status_code=500)


@app.on_event("startup")
def startup() -> None:
    Base.metadata.create_all(bind=engine)
    ensure_sqlite_schema_compatibility()
    with SessionLocal() as db:
        case_count = db.scalar(select(func.count(ReceivableCase.id))) or 0
        if case_count == 0 and demo_seeding_enabled():
            _seed_demo_data(db)
            logger.info("seeded_demo_data reason=empty_database")
        elif case_count == 0:
            logger.info("demo_seed_skipped reason=disabled_or_production")


def _seed_demo_data(db: Session) -> None:
    examples = [
        CaseCreate(
            buyer_name="Acme Retail Pvt. Ltd.", invoice_number="INV-1042", invoice_date=date(2026, 11, 18), due_date=date(2026, 12, 2),
            invoice_amount=200000, po_number="PO-7781", po_amount=180000, invoiced_quantity=100, ordered_quantity=100,
            delivered_quantity=100, amount_received=0, notes="Buyer has not confirmed the price difference.",
        ),
        CaseCreate(
            buyer_name="VedaMart Distribution", invoice_number="INV-1088", invoice_date=date(2026, 11, 25), due_date=date(2026, 12, 10),
            invoice_amount=85000, po_number="PO-7810", po_amount=85000, invoiced_quantity=100, ordered_quantity=100,
            delivered_quantity=80, amount_received=0, notes="Delivery record indicates fewer units than the invoice.",
        ),
        CaseCreate(
            buyer_name="Kaveri Foods", invoice_number="INV-0994", invoice_date=date(2026, 10, 1), due_date=date(2026, 10, 31),
            invoice_amount=42000, po_number="PO-7440", po_amount=42000, invoiced_quantity=40, ordered_quantity=40,
            delivered_quantity=40, amount_received=42000, notes="Sample fully paid invoice.",
        ),
        CaseCreate(
            buyer_name="Northstar Components", invoice_number="INV-1103", invoice_date=date(2026, 12, 1), due_date=date(2026, 12, 26),
            invoice_amount=126000, po_number="PO-7902", po_amount=126000, invoiced_quantity=60, ordered_quantity=60,
            delivered_quantity=None, amount_received=25000, notes="Delivery confirmation has not yet been entered.",
        ),
        CaseCreate(
            buyer_name="Aster Office Supplies", invoice_number="INV-1024", invoice_date=date(2026, 11, 2), due_date=date(2026, 12, 5),
            invoice_amount=64000, po_number="PO-7599", po_amount=64000, invoiced_quantity=50, ordered_quantity=50,
            delivered_quantity=50, amount_received=0, notes="Figures reconcile; payment is still outstanding after the due date.",
        ),
    ]
    for payload in examples:
        row = ReceivableCase(**payload.model_dump())
        result = reconcile_case(row)
        row.issues = result["issues"]
        row.status = result["status"]
        row.priority = result["priority"]
        row.outstanding_amount = result["outstanding_amount"]
        row.last_reconciled_at = result["reconciled_at"]
        db.add(row)
    db.commit()


def _case_query(db: Session, case_id: int) -> ReceivableCase:
    row = db.scalar(
        select(ReceivableCase)
        .where(ReceivableCase.id == case_id)
        .options(selectinload(ReceivableCase.documents), selectinload(ReceivableCase.actions))
    )
    if row is None:
        raise HTTPException(status_code=404, detail="Receivable case not found")
    return row


@app.get("/login", include_in_schema=False)
def login_page(request: Request):
    response = FileResponse(STATIC_DIR / "login.html")
    ensure_csrf_cookie(request, response)
    return response


@app.get("/", include_in_schema=False)
def home(request: Request):
    """Public demo workspace. Real operator data/actions remain behind authenticated APIs."""
    response = FileResponse(STATIC_DIR / "index.html")
    ensure_csrf_cookie(request, response)
    return response


# --- Public read-only demo API (synthetic data only; no DB reads/writes) ---
@app.api_route("/api/demo/meta", methods=["GET", "HEAD"])
def demo_meta():
    """Demo reference date used for all relative dates and date-derived states."""
    return {"today": demo_today().isoformat(), "timezone": "Asia/Kolkata"}


@app.api_route("/api/demo/cases", response_model=list[CaseOut], methods=["GET", "HEAD"])
def demo_list_cases():
    return list_demo_cases()


@app.api_route("/api/demo/action-queue", response_model=list[ActionQueueItemOut], methods=["GET", "HEAD"])
def demo_action_queue(limit: int = 5):
    limit = max(0, min(limit, 500))
    return get_demo_queue(limit=limit)


@app.api_route("/api/demo/cases/{case_id}", response_model=CaseOut, methods=["GET", "HEAD"])
def demo_get_case(case_id: int):
    case = get_demo_case(case_id)
    if case is None:
        raise HTTPException(status_code=404, detail="Demo case not found")
    return case


@app.api_route("/api/demo/cases/{case_id}/draft", response_model=DraftOut, methods=["GET", "HEAD"])
def demo_get_draft(case_id: int):
    draft = get_demo_draft(case_id)
    if draft is None:
        raise HTTPException(status_code=404, detail="Demo case not found")
    return draft


@app.api_route("/api/demo/documents/{document_id}/download", methods=["GET", "HEAD"])
def demo_download_document(document_id: int):
    resolved = get_demo_document_file(document_id)
    if resolved is None:
        raise HTTPException(status_code=404, detail="Demo document not found")
    path, original_filename = resolved
    return FileResponse(
        path,
        media_type="text/plain; charset=utf-8",
        filename=sanitize_filename(original_filename),
        headers={"X-Content-Type-Options": "nosniff"},
    )


@app.get("/api/health")
def health():
    return {"status": "ok", "app": "ClearDue", "version": "0.2.0", "document_extraction": "gemini_optional"}


@app.get("/api/ready")
def readiness():
    """Readiness probe: confirms the app can serve requests that need the database."""
    if not check_database_ready():
        return JSONResponse({"status": "not_ready"}, status_code=503)
    return {"status": "ready"}


@app.get("/api/auth/session", include_in_schema=False)
def auth_session(request: Request):
    """Public login-state probe; carries no financial data and refreshes the CSRF cookie."""
    response = JSONResponse({"authenticated": session_is_authenticated(request)})
    ensure_csrf_cookie(request, response)
    return response


@app.post("/api/auth/login", include_in_schema=False)
async def login(request: Request):
    key = client_key(request)
    retry_after = LOGIN_THROTTLE.retry_after(key)
    if retry_after:
        return JSONResponse(
            {"detail": "Too many sign-in attempts. Try again shortly."},
            status_code=429,
            headers={"Retry-After": str(retry_after)},
        )

    try:
        payload = await request.json()
    except Exception:
        payload = {}
    username = str(payload.get("username") or "") if isinstance(payload, dict) else ""
    password = str(payload.get("password") or "") if isinstance(payload, dict) else ""

    if not username or not password or not credentials_match(username, password, AUTH_CONFIG):
        LOGIN_THROTTLE.record_failure(key)
        return JSONResponse({"detail": "Invalid username or password."}, status_code=401)

    LOGIN_THROTTLE.reset(key)
    # Replace all prior session state on success to prevent session fixation.
    request.session.clear()
    request.session["authenticated"] = True
    request.session["sid"] = secrets.token_urlsafe(16)
    request.session["issued_at"] = time.time()
    return JSONResponse({"authenticated": True})


@app.post("/api/auth/logout", include_in_schema=False)
def logout(request: Request):
    request.session.clear()
    response = Response(status_code=204)
    response.delete_cookie("cleardue_session", path="/")
    response.delete_cookie("cleardue_csrf", path="/")
    return response


@app.get("/api/cases", response_model=list[CaseOut])
def list_cases(db: Session = Depends(get_db)):
    return db.scalars(
        select(ReceivableCase)
        .options(selectinload(ReceivableCase.documents), selectinload(ReceivableCase.actions))
        .order_by(ReceivableCase.due_date.asc())
    ).all()


@app.get("/api/action-queue", response_model=list[ActionQueueItemOut])
def get_action_queue(limit: int = 5, db: Session = Depends(get_db)):
    # Recalculate from current case data (no stale stored scores).
    limit = max(0, min(limit, 500))
    rows = db.scalars(
        select(ReceivableCase)
        .options(selectinload(ReceivableCase.documents), selectinload(ReceivableCase.actions))
    ).all()
    return build_action_queue(rows, limit=limit)


@app.post("/api/cases", response_model=CaseOut, status_code=201)
def create_case(payload: CaseCreate, db: Session = Depends(get_db)):
    row = ReceivableCase(**payload.model_dump())
    result = reconcile_case(row)
    row.issues = result["issues"]
    row.status = result["status"]
    row.priority = result["priority"]
    row.outstanding_amount = result["outstanding_amount"]
    row.last_reconciled_at = result["reconciled_at"]
    db.add(row)
    db.flush()
    db.add(CaseAction(case_id=row.id, action_type="case_created", description="Receivables case created and reconciled."))
    db.commit()
    return _case_query(db, row.id)


@app.get("/api/cases/{case_id}", response_model=CaseOut)
def get_case(case_id: int, db: Session = Depends(get_db)):
    return _case_query(db, case_id)


@app.post("/api/cases/{case_id}/reconcile", response_model=CaseOut)
def run_reconciliation(case_id: int, db: Session = Depends(get_db)):
    row = _case_query(db, case_id)
    result = reconcile_case(row)
    row.issues = result["issues"]
    row.status = result["status"]
    row.priority = result["priority"]
    row.outstanding_amount = result["outstanding_amount"]
    row.last_reconciled_at = result["reconciled_at"]
    db.add(CaseAction(case_id=row.id, action_type="reconciled", description="Reconciliation rules were rerun."))
    db.commit()
    db.expire(row, ["actions"])
    return _case_query(db, row.id)


@app.post("/api/cases/{case_id}/documents", response_model=CaseOut)
async def upload_document(
    case_id: int,
    document_type: str,
    file: UploadFile = File(...),
    db: Session = Depends(get_db),
):
    row = _case_query(db, case_id)
    if document_type not in DOCUMENT_TYPES:
        raise HTTPException(status_code=400, detail=f"document_type must be one of: {', '.join(sorted(DOCUMENT_TYPES))}")
    original_filename = sanitize_filename(file.filename)
    suffix = Path(original_filename).suffix.lower()
    if suffix not in ALLOWED_EXTENSIONS:
        raise HTTPException(status_code=400, detail="Unsupported file type. Upload PDF, image, TXT, DOCX, XLSX or CSV.")
    content = await file.read(MAX_UPLOAD_BYTES + 1)
    if not content:
        raise HTTPException(status_code=400, detail="The uploaded file is empty")
    if len(content) > MAX_UPLOAD_BYTES:
        raise HTTPException(status_code=413, detail="Maximum upload size is 15 MB")
    try:
        validated_suffix = validate_upload_content(original_filename, content)
    except ValidationError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    if validated_suffix != suffix:
        raise HTTPException(status_code=400, detail="File extension does not match file contents")
    stored_name = f"case-{case_id}-{uuid.uuid4().hex}{validated_suffix}"
    storage = get_storage()
    try:
        stored = storage.save(
            content=content,
            filename=stored_name,
            case_id=row.id,
            content_type=trusted_content_type_for_suffix(validated_suffix),
        )
    except StorageError as exc:
        logger.warning("document_storage_upload_failed case_id=%s type=%s", row.id, document_type)
        raise HTTPException(status_code=503, detail="Document storage is unavailable. Please try again.") from exc

    doc = CaseDocument(
        case_id=row.id,
        document_type=document_type,
        original_filename=original_filename,
        stored_filename=stored_name,
        storage_backend=stored.backend,
        storage_key=stored.key,
        content_type=trusted_content_type_for_suffix(validated_suffix),
        size_bytes=stored.size_bytes,
    )
    db.add(doc)
    db.add(CaseAction(case_id=row.id, action_type="document_uploaded", description=f"{document_type.replace('_', ' ').title()} attached: {doc.original_filename}"))
    try:
        db.commit()
    except Exception:
        # Avoid orphaned cloud objects when DB metadata commit fails.
        try:
            storage.delete(stored.key)
        except Exception:
            logger.warning("document_storage_compensation_failed case_id=%s", row.id)
        db.rollback()
        raise
    logger.info(
        "document_uploaded case_id=%s document_id=%s type=%s bytes=%s backend=%s",
        row.id,
        doc.id,
        document_type,
        len(content),
        stored.backend,
    )
    db.expire(row, ["documents", "actions"])
    return _case_query(db, row.id)


@app.get("/api/documents/{document_id}/download")
def download_document(document_id: int, db: Session = Depends(get_db)):
    document = db.get(CaseDocument, document_id)
    if document is None:
        raise HTTPException(status_code=404, detail="Document not found")
    storage = get_storage_for_backend(document.storage_backend or storage_backend_name())
    key = document.storage_key or document.stored_filename
    try:
        content = storage.get_bytes(key)
    except StorageNotFoundError as exc:
        raise HTTPException(status_code=404, detail="Stored document file is missing") from exc
    except StorageError as exc:
        logger.warning("document_storage_download_failed document_id=%s", document_id)
        raise HTTPException(status_code=503, detail="Document storage is unavailable.") from exc
    suffix = Path(document.stored_filename).suffix.lower()
    media_type = trusted_content_type_for_suffix(suffix) if suffix in ALLOWED_EXTENSIONS else "application/octet-stream"
    safe_name = sanitize_filename(document.original_filename)
    return Response(
        content=content,
        media_type=media_type,
        headers={
            "Content-Disposition": f'attachment; filename="{safe_name}"',
            "X-Content-Type-Options": "nosniff",
        },
    )


@app.post("/api/documents/{document_id}/extract", response_model=CaseOut)
def extract_document(document_id: int, db: Session = Depends(get_db)):
    document = db.get(CaseDocument, document_id)
    if document is None:
        raise HTTPException(status_code=404, detail="Document not found")
    storage = get_storage_for_backend(document.storage_backend or storage_backend_name())
    key = document.storage_key or document.stored_filename
    suffix = Path(document.stored_filename).suffix.lower()

    document.extraction_status = "processing"
    document.extraction_error = None
    db.commit()

    try:
        with storage.local_path_for_processing(key, suffix=suffix) as local_path:
            extracted = extract_document_fields(local_path, document.document_type)
        payload = validate_extraction_payload(extracted.model_dump(mode="json"))
        document.extraction_data = payload
        document.extraction_status = "ready_for_review"
        document.extraction_error = None
        document.extracted_at = datetime.now(timezone.utc)
        db.add(CaseAction(
            case_id=document.case_id,
            action_type="document_extracted",
            description=f"Fields extracted from {document.original_filename}; operator review is required.",
        ))
        db.commit()
    except StorageNotFoundError as exc:
        document.extraction_status = "failed"
        document.extraction_error = "Stored document file is missing."
        db.commit()
        raise HTTPException(status_code=404, detail="Stored document file is missing") from exc
    except StorageError as exc:
        document.extraction_status = "failed"
        document.extraction_error = "Document storage is unavailable."
        db.commit()
        logger.warning("document_storage_read_failed case_id=%s document_id=%s", document.case_id, document.id)
        raise HTTPException(status_code=503, detail="Document storage is unavailable.") from exc
    except ValidationError as exc:
        document.extraction_status = "failed"
        document.extraction_error = "Extracted values failed server-side validation."
        db.commit()
        logger.warning("document_extraction_invalid case_id=%s document_id=%s", document.case_id, document.id)
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except DocumentIntelligenceUnavailable as exc:
        document.extraction_status = "not_started"
        document.extraction_error = str(exc)
        db.commit()
        logger.warning("document_extraction_unavailable case_id=%s document_id=%s", document.case_id, document.id)
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    except DocumentExtractionError as exc:
        document.extraction_status = "failed"
        document.extraction_error = str(exc)
        db.commit()
        logger.warning("document_extraction_failed case_id=%s document_id=%s", document.case_id, document.id)
        raise HTTPException(status_code=502, detail=str(exc)) from exc

    return _case_query(db, document.case_id)


@app.post("/api/documents/{document_id}/apply-extraction", response_model=CaseOut)
def apply_document_extraction(document_id: int, db: Session = Depends(get_db)):
    document = db.get(CaseDocument, document_id)
    if document is None:
        raise HTTPException(status_code=404, detail="Document not found")
    if not document.extraction_data:
        raise HTTPException(status_code=409, detail="Extract the document before applying its fields")

    try:
        safe_extraction = validate_extraction_payload(document.extraction_data)
    except ValidationError as exc:
        raise HTTPException(status_code=422, detail=f"Stored extraction data is invalid: {exc}") from exc

    row = _case_query(db, document.case_id)
    applied_fields = apply_extraction_to_case(row, document.document_type, safe_extraction)
    if not applied_fields:
        raise HTTPException(
            status_code=422,
            detail="No applicable fields were extracted for this document type. Review the document or enter the figures manually.",
        )

    result = reconcile_case(row)
    row.issues = result["issues"]
    row.status = result["status"]
    row.priority = result["priority"]
    row.outstanding_amount = result["outstanding_amount"]
    row.last_reconciled_at = result["reconciled_at"]
    document.applied_at = datetime.now(timezone.utc)
    db.add(CaseAction(
        case_id=row.id,
        action_type="extraction_applied",
        description="Operator applied extracted fields: " + ", ".join(applied_fields) + ". Reconciliation was rerun.",
    ))
    db.commit()
    return _case_query(db, row.id)


@app.post("/api/cases/{case_id}/draft-followup", response_model=DraftOut)
def draft_followup(case_id: int, db: Session = Depends(get_db)):
    row = _case_query(db, case_id)
    draft = build_followup_draft(row)
    db.add(CaseAction(case_id=row.id, action_type="draft_created", description="A follow-up email draft was generated for human review."))
    db.commit()
    return draft


@app.post("/api/cases/{case_id}/mark-resolved", response_model=CaseOut)
def mark_resolved(case_id: int, db: Session = Depends(get_db)):
    row = _case_query(db, case_id)
    row.status = "Resolved — verify payment"
    db.add(CaseAction(case_id=row.id, action_type="marked_resolved", description="Operator marked the case resolved. Payment status must still be verified separately."))
    db.commit()
    db.expire(row, ["actions"])
    return _case_query(db, row.id)


@app.delete("/api/cases/{case_id}", status_code=204)
def delete_case(case_id: int, db: Session = Depends(get_db)):
    row = _case_query(db, case_id)
    docs = [(document.storage_backend or storage_backend_name(), document.storage_key or document.stored_filename) for document in row.documents]
    db.delete(row)
    db.commit()
    # Delete stored objects after DB commit; log but do not fail the API if an object is already missing.
    for backend_name, key in docs:
        try:
            storage = get_storage_for_backend(backend_name)
            storage.delete(key)
        except StorageNotFoundError:
            continue
        except StorageError:
            logger.warning("document_storage_delete_failed case_id=%s", case_id)
