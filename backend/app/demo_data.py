from __future__ import annotations

import os
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

from .services.prioritization import build_action_queue
from .services.reconciliation import build_followup_draft, reconcile_case

SAMPLE_DOCS_DIR = Path(__file__).resolve().parents[2] / "sample_documents"
DEMO_TZ = ZoneInfo("Asia/Kolkata")


def demo_today(today: date | None = None) -> date:
    """Reference date for demo calculations.

    Uses Asia/Kolkata current date by default so the public demo stays realistic.
    Tests can pass an explicit date or set CLEAR_DUE_DEMO_TODAY=YYYY-MM-DD.
    """
    if today is not None:
        return today
    override = (os.getenv("CLEAR_DUE_DEMO_TODAY") or "").strip()
    if override:
        return date.fromisoformat(override)
    return datetime.now(DEMO_TZ).date()


def _demo_now(today: date) -> datetime:
    return datetime.combine(today, time(9, 30), tzinfo=DEMO_TZ)



@dataclass
class DemoDocument:
    id: int
    case_id: int
    document_type: str
    original_filename: str
    content_type: str
    size_bytes: int
    storage_backend: str = "demo"
    storage_key: str = ""
    extraction_status: str = "not_started"
    extraction_data: dict | None = None
    extraction_error: str | None = None
    extracted_at: datetime | None = None
    applied_at: datetime | None = None
    uploaded_at: datetime | None = None


@dataclass
class DemoAction:
    id: int
    case_id: int
    action_type: str
    description: str
    created_at: datetime | None = None


@dataclass
class DemoCase:
    id: int
    buyer_name: str
    invoice_number: str
    invoice_date: date | None
    due_date: date
    invoice_amount: float
    po_number: str
    po_amount: float
    invoiced_quantity: float
    ordered_quantity: float
    delivered_quantity: float | None
    amount_received: float
    notes: str | None
    documents: list[DemoDocument]
    actions: list[DemoAction]
    status: str = "Needs review"
    priority: str = "Normal"
    issues: list[dict] = None  # type: ignore[assignment]
    outstanding_amount: float = 0.0
    last_reconciled_at: datetime | None = None
    created_at: datetime | None = None
    updated_at: datetime | None = None


def _reconcile(case: DemoCase, today: date) -> DemoCase:
    result = reconcile_case(case, today=today)
    case.issues = result["issues"]
    case.status = result["status"]
    case.priority = result["priority"]
    case.outstanding_amount = result["outstanding_amount"]
    # Keep deterministic/stable demo timestamp (reconcile_case returns current UTC time).
    case.last_reconciled_at = _demo_now(today)
    return case


def _case(*, today: date, now: datetime, **kwargs) -> DemoCase:
    case = DemoCase(created_at=now, updated_at=now, issues=[], **kwargs)
    for doc in case.documents:
        if doc.uploaded_at is None:
            doc.uploaded_at = now
    for action in case.actions:
        if action.created_at is None:
            action.created_at = now
    return _reconcile(case, today)


def _doc(doc_id: int, case_id: int, document_type: str, filename: str) -> DemoDocument:
    path = SAMPLE_DOCS_DIR / filename
    size = path.stat().st_size if path.exists() else 0
    return DemoDocument(
        id=doc_id,
        case_id=case_id,
        document_type=document_type,
        original_filename=filename,
        content_type="text/plain; charset=utf-8",
        size_bytes=size,
        storage_backend="demo",
        storage_key=filename,
        extraction_status="not_started",
    )


def _build_cases(today: date) -> list[DemoCase]:
    """Build synthetic demo cases relative to `today`.

    Relative dates keep overdue/due-soon/queue states realistic over time.
    """
    now = _demo_now(today)
    cases = [
        _case(
            today=today,
            now=now,
            id=1001,
            buyer_name="Acme Retail Pvt. Ltd.",
            invoice_number="INV-1042",
            invoice_date=today - timedelta(days=56),
            due_date=today - timedelta(days=41),
            invoice_amount=200000,
            po_number="PO-7781",
            po_amount=180000,
            invoiced_quantity=100,
            ordered_quantity=100,
            delivered_quantity=100,
            amount_received=0,
            notes="Illustrative case: invoice amount differs from PO; delivered quantity matches.",
            documents=[
                _doc(5001, 1001, "invoice", "01_sample_invoice_acme.txt"),
                _doc(5002, 1001, "purchase_order", "02_sample_purchase_order_acme.txt"),
                _doc(5003, 1001, "delivery_proof", "03_sample_delivery_proof_acme.txt"),
            ],
            actions=[
                DemoAction(9001, 1001, "case_created", "Receivables case created and reconciled.", now - timedelta(days=40)),
                DemoAction(9002, 1001, "document_uploaded", "Invoice attached: 01_sample_invoice_acme.txt", now - timedelta(days=40)),
            ],
        ),
        _case(
            today=today,
            now=now,
            id=1002,
            buyer_name="VedaMart Distribution",
            invoice_number="INV-1088",
            invoice_date=today - timedelta(days=49),
            due_date=today - timedelta(days=34),
            invoice_amount=85000,
            po_number="PO-7810",
            po_amount=85000,
            invoiced_quantity=100,
            ordered_quantity=100,
            delivered_quantity=80,
            amount_received=0,
            notes="Illustrative case: billed quantity exceeds delivered quantity.",
            documents=[
                _doc(5004, 1002, "invoice", "01_sample_invoice_acme.txt"),
                _doc(5005, 1002, "delivery_proof", "03_sample_delivery_proof_acme.txt"),
            ],
            actions=[DemoAction(9003, 1002, "case_created", "Receivables case created and reconciled.", now - timedelta(days=33))],
        ),
        _case(
            today=today,
            now=now,
            id=1003,
            buyer_name="Northstar Components",
            invoice_number="INV-1103",
            invoice_date=today - timedelta(days=20),
            due_date=today + timedelta(days=5),
            invoice_amount=126000,
            po_number="PO-7902",
            po_amount=126000,
            invoiced_quantity=60,
            ordered_quantity=60,
            delivered_quantity=None,
            amount_received=25000,
            notes="Illustrative case: partial payment received; delivery confirmation is missing.",
            documents=[_doc(5006, 1003, "invoice", "01_sample_invoice_acme.txt")],
            actions=[DemoAction(9004, 1003, "case_created", "Receivables case created and reconciled.", now - timedelta(days=19))],
        ),
        _case(
            today=today,
            now=now,
            id=1004,
            buyer_name="Aster Office Supplies",
            invoice_number="INV-1024",
            invoice_date=today - timedelta(days=35),
            due_date=today - timedelta(days=10),
            invoice_amount=64000,
            po_number="PO-7599",
            po_amount=64000,
            invoiced_quantity=50,
            ordered_quantity=50,
            delivered_quantity=50,
            amount_received=0,
            notes="Illustrative case: figures reconcile but payment is overdue.",
            documents=[
                _doc(5007, 1004, "invoice", "01_sample_invoice_acme.txt"),
                _doc(5008, 1004, "purchase_order", "02_sample_purchase_order_acme.txt"),
            ],
            actions=[DemoAction(9005, 1004, "case_created", "Receivables case created and reconciled.", now - timedelta(days=9))],
        ),
        _case(
            today=today,
            now=now,
            id=1005,
            buyer_name="Kaveri Foods",
            invoice_number="INV-0994",
            invoice_date=today - timedelta(days=90),
            due_date=today - timedelta(days=60),
            invoice_amount=42000,
            po_number="PO-7440",
            po_amount=42000,
            invoiced_quantity=40,
            ordered_quantity=40,
            delivered_quantity=40,
            amount_received=42000,
            notes="Illustrative case: fully paid and reconciled.",
            documents=[_doc(5009, 1005, "invoice", "01_sample_invoice_acme.txt")],
            actions=[
                DemoAction(9006, 1005, "case_created", "Receivables case created and reconciled.", now - timedelta(days=59)),
                DemoAction(9007, 1005, "marked_resolved", "Payment confirmed and case closed (illustrative).", now - timedelta(days=58)),
            ],
        ),
    ]
    # Keep deterministic order (matches dashboard expectation / due date asc)
    cases.sort(key=lambda c: (c.due_date, c.id))
    return cases


def _build_snapshot(today: date | None = None) -> dict:
    today = demo_today(today)
    cases = _build_cases(today)
    cases_by_id = {c.id: c for c in cases}
    documents_by_id = {d.id: d for c in cases for d in c.documents}
    return {
        "today": today,
        "cases": cases,
        "cases_by_id": cases_by_id,
        "documents_by_id": documents_by_id,
    }


# Only these files are downloadable in public demo mode.
DEMO_ALLOWED_DOWNLOAD_FILES: dict[str, Path] = {
    "01_sample_invoice_acme.txt": (SAMPLE_DOCS_DIR / "01_sample_invoice_acme.txt").resolve(),
    "02_sample_purchase_order_acme.txt": (SAMPLE_DOCS_DIR / "02_sample_purchase_order_acme.txt").resolve(),
    "03_sample_delivery_proof_acme.txt": (SAMPLE_DOCS_DIR / "03_sample_delivery_proof_acme.txt").resolve(),
}


def _dt(value: datetime | None) -> str | None:
    if value is None:
        return None
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.isoformat()


def _date(value: date | None) -> str | None:
    return value.isoformat() if value else None


def document_to_dict(doc: DemoDocument) -> dict:
    return {
        "id": doc.id,
        "document_type": doc.document_type,
        "original_filename": doc.original_filename,
        "content_type": doc.content_type,
        "size_bytes": doc.size_bytes,
        "extraction_status": doc.extraction_status,
        "extraction_data": doc.extraction_data,
        "extraction_error": doc.extraction_error,
        "extracted_at": _dt(doc.extracted_at),
        "applied_at": _dt(doc.applied_at),
        "uploaded_at": _dt(doc.uploaded_at),
    }


def action_to_dict(action: DemoAction) -> dict:
    return {
        "id": action.id,
        "action_type": action.action_type,
        "description": action.description,
        "created_at": _dt(action.created_at),
    }


def case_to_dict(case: DemoCase) -> dict:
    return {
        "id": case.id,
        "buyer_name": case.buyer_name,
        "invoice_number": case.invoice_number,
        "invoice_date": _date(case.invoice_date),
        "due_date": _date(case.due_date),
        "invoice_amount": case.invoice_amount,
        "po_number": case.po_number,
        "po_amount": case.po_amount,
        "invoiced_quantity": case.invoiced_quantity,
        "ordered_quantity": case.ordered_quantity,
        "delivered_quantity": case.delivered_quantity,
        "amount_received": case.amount_received,
        "outstanding_amount": case.outstanding_amount,
        "notes": case.notes,
        "status": case.status,
        "priority": case.priority,
        "issues": case.issues,
        "last_reconciled_at": _dt(case.last_reconciled_at),
        "created_at": _dt(case.created_at),
        "updated_at": _dt(case.updated_at),
        "documents": [document_to_dict(d) for d in case.documents],
        "actions": [action_to_dict(a) for a in case.actions],
    }


def list_demo_cases(today: date | None = None) -> list[dict]:
    snapshot = _build_snapshot(today)
    return [case_to_dict(c) for c in snapshot["cases"]]


def get_demo_case(case_id: int, today: date | None = None) -> dict | None:
    snapshot = _build_snapshot(today)
    case = snapshot["cases_by_id"].get(case_id)
    return case_to_dict(case) if case else None


def get_demo_queue(limit: int = 5, today: date | None = None) -> list[dict]:
    snapshot = _build_snapshot(today)
    return build_action_queue(snapshot["cases"], today=snapshot["today"], limit=limit)


def get_demo_draft(case_id: int, today: date | None = None) -> dict | None:
    snapshot = _build_snapshot(today)
    case = snapshot["cases_by_id"].get(case_id)
    if case is None:
        return None
    draft = build_followup_draft(case, today=snapshot["today"])
    return {
        "subject": draft["subject"],
        "body": draft["body"],
        "rationale": draft["rationale"],
        "findings": draft.get("findings", []),
    }


def get_demo_document_file(document_id: int, today: date | None = None) -> tuple[Path, str] | None:
    snapshot = _build_snapshot(today)
    doc = snapshot["documents_by_id"].get(document_id)
    if doc is None:
        return None
    path = DEMO_ALLOWED_DOWNLOAD_FILES.get(doc.storage_key)
    if path is None or not path.is_file():
        return None
    # Safety: ensure resolved path is inside the allowed sample docs dir.
    docs_root = SAMPLE_DOCS_DIR.resolve()
    if docs_root not in path.parents and path != docs_root:
        return None
    return path, doc.original_filename
