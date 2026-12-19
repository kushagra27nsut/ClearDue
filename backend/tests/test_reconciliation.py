from datetime import date
from types import SimpleNamespace

from app.services.reconciliation import build_followup_draft, reconcile_case


def make_case(**overrides):
    data = {
        "invoice_amount": 1000.0,
        "po_amount": 1000.0,
        "invoiced_quantity": 10.0,
        "ordered_quantity": 10.0,
        "delivered_quantity": 10.0,
        "amount_received": 0.0,
        "due_date": date(2026, 12, 10),
        "buyer_name": "Example Buyer",
        "invoice_number": "INV-100",
        "po_number": "PO-100",
        "outstanding_amount": 1000.0,
        "status": "Overdue",
        "issues": [],
    }
    data.update(overrides)
    return SimpleNamespace(**data)


def test_amount_mismatch_is_flagged():
    result = reconcile_case(make_case(invoice_amount=1200, po_amount=1000), today=date(2026, 12, 19))
    assert result["status"] == "Needs review"
    assert result["issues"][0]["code"] == "AMOUNT_MISMATCH"
    assert result["issues"][0]["difference"] == 200


def test_billed_quantity_above_delivered_quantity_is_flagged():
    result = reconcile_case(make_case(delivered_quantity=8), today=date(2026, 12, 19))
    assert "BILLED_ABOVE_DELIVERED" in {issue["code"] for issue in result["issues"]}
    assert result["status"] == "Needs review"


def test_missing_delivery_quantity_is_not_assumed_to_be_zero():
    result = reconcile_case(make_case(delivered_quantity=None), today=date(2026, 12, 19))
    assert "DELIVERY_QUANTITY_MISSING" in {issue["code"] for issue in result["issues"]}


def test_overdue_status_only_when_balance_is_outstanding_and_no_issues():
    result = reconcile_case(make_case(), today=date(2026, 12, 19))
    assert result["status"] == "Overdue"
    assert result["days_overdue"] == 9


def test_fully_paid_case_has_zero_outstanding():
    result = reconcile_case(make_case(amount_received=1000), today=date(2026, 12, 19))
    assert result["status"] == "Paid"
    assert result["outstanding_amount"] == 0


def test_partial_payment_uses_only_remaining_balance():
    result = reconcile_case(make_case(invoice_amount=1000, amount_received=250), today=date(2026, 12, 19))
    assert result["outstanding_amount"] == 750


def test_followup_draft_for_disputed_invoice_asks_for_clarification():
    case = make_case(
        status="Needs review",
        due_date=date(2026, 12, 20),  # not overdue, keeps scenario focused
        issues=[{"code": "AMOUNT_MISMATCH", "title": "Invoice and purchase order amounts differ"}],
    )
    draft = build_followup_draft(case, today=date(2026, 12, 19))
    assert "Clarification required" in draft["subject"]
    assert "clarif" in draft["body"].lower()
    assert "supporting" in draft["body"].lower()
