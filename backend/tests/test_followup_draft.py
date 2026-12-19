from datetime import date
from types import SimpleNamespace

from app.services.reconciliation import build_followup_draft, reconcile_case


def make_case(**overrides):
    data = {
        "buyer_name": "Acme Retail Pvt. Ltd.",
        "invoice_number": "INV-1042",
        "po_number": "PO-7781",
        "invoice_date": date(2026, 11, 18),
        "due_date": date(2026, 12, 2),
        "invoice_amount": 200000.0,
        "po_amount": 180000.0,
        "invoiced_quantity": 100.0,
        "ordered_quantity": 100.0,
        "delivered_quantity": 100.0,
        "amount_received": 0.0,
        "outstanding_amount": 200000.0,
        "status": "Needs review",
        "issues": [],
        "documents": [],
    }
    data.update(overrides)
    return SimpleNamespace(**data)


def test_amount_discrepancy_draft_includes_amounts_difference_and_action():
    case = make_case(
        issues=[{
            "code": "AMOUNT_MISMATCH",
            "severity": "high",
            "title": "Invoice and purchase order amounts differ",
            "detail": "Invoice is ₹2,00,000.00; purchase order is ₹1,80,000.00.",
            "difference": 20000.0,
            "recommended_action": "Check...",
        }]
    )
    draft = build_followup_draft(case, today=date(2026, 12, 19))

    assert "INV-1042" in draft["subject"]
    assert "PO-7781" in draft["subject"] or "PO-7781" in draft["body"]
    assert "₹2,00,000" in draft["body"]
    assert "₹1,80,000" in draft["body"]
    assert "₹20,000" in draft["body"]
    assert "Acme Retail Pvt. Ltd." in draft["body"]
    assert "clarif" in draft["body"].lower()
    assert "supporting" in draft["body"].lower()
    # should not blindly demand payment as the only action
    assert "clarif" in draft["body"].lower()
    assert any("mismatch" in f.lower() for f in draft["findings"])


def test_quantity_discrepancy_is_reported_when_quantities_differ():
    case = make_case(
        invoice_amount=100000.0, po_amount=100000.0, outstanding_amount=100000.0,
        invoiced_quantity=100.0, ordered_quantity=90.0, delivered_quantity=90.0,
        issues=[{
            "code": "QUANTITY_ABOVE_PO", "severity": "high",
            "title": "Invoiced quantity exceeds ordered quantity",
            "detail": "Invoice quantity is 100; purchase order quantity is 90.",
            "difference": 10.0, "recommended_action": "Verify..."
        }]
    )
    draft = build_followup_draft(case, today=date(2026, 12, 19))
    assert "100" in draft["body"]
    assert "90" in draft["body"]
    assert "quantity" in draft["body"].lower()
    assert "clarif" in draft["body"].lower() or "confirm" in draft["body"].lower()


def test_no_quantity_discrepancy_when_quantities_match():
    case = make_case(
        issues=[{
            "code": "AMOUNT_MISMATCH", "severity": "high",
            "title": "Invoice and purchase order amounts differ",
            "detail": "x", "difference": 20000.0, "recommended_action": "x"
        }]
    )
    draft = build_followup_draft(case, today=date(2026, 12, 19))
    # Should mention quantities match (positive confirmation) but NOT report a quantity discrepancy
    assert "quantity mismatch" not in draft["body"].lower()
    assert "match" in draft["body"].lower()
    joined_findings = " ".join(draft["findings"]).lower()
    assert "quantity mismatch" not in joined_findings


def test_overdue_invoice_without_discrepancy_requests_payment_timeline():
    case = make_case(
        invoice_amount=64000.0, po_amount=64000.0, outstanding_amount=64000.0,
        due_date=date(2026, 12, 5),
        status="Overdue",
        issues=[],
    )
    draft = build_followup_draft(case, today=date(2026, 12, 19))
    assert "overdue" in draft["subject"].lower() or "overdue" in draft["body"].lower()
    assert "05 Dec 2026" in draft["body"]
    assert "₹64,000" in draft["body"]
    assert "expected payment date" in draft["body"].lower()
    # no discrepancy -> should not ask to clarify mismatch
    assert "difference between invoice" not in draft["body"].lower()


def test_overdue_with_unresolved_discrepancy_requests_clarification_then_timeline():
    case = make_case(
        issues=[{
            "code": "AMOUNT_MISMATCH", "severity": "high",
            "title": "Invoice and purchase order amounts differ",
            "detail": "x", "difference": 20000.0, "recommended_action": "x"
        }],
        due_date=date(2026, 12, 2),
        outstanding_amount=200000.0,
        status="Needs review",
    )
    draft = build_followup_draft(case, today=date(2026, 12, 19))
    body = draft["body"].lower()
    assert "₹20,000" in draft["body"]
    assert "overdue" in body
    assert "clarif" in body
    # must ask for payment timeline after clarification, not blindly demand payment
    assert "expected payment date" in body
    assert "once the above discrepancy" in body or "once" in body
    # should not say "pay now" / "immediately"
    assert "pay immediately" not in body
    assert "legal" not in body


def test_partial_payment_mentions_received_and_remaining_not_full_as_due():
    case = make_case(
        invoice_amount=126000.0, po_amount=126000.0, amount_received=25000.0, outstanding_amount=101000.0,
        status="Overdue", issues=[], due_date=date(2026, 12, 10),
    )
    draft = build_followup_draft(case, today=date(2026, 12, 19))
    assert "₹1,26,000" in draft["body"]  # original invoice amount mentioned
    assert "₹25,000" in draft["body"]    # received
    assert "₹1,01,000" in draft["body"]  # remaining outstanding
    # should not present full invoice as the amount to pay now
    assert "outstanding balance of ₹1,01,000" in draft["body"]
    assert "partial payment" in draft["body"].lower()


def test_missing_supporting_document_requested():
    case = make_case(
        delivered_quantity=None,
        issues=[{
            "code": "DELIVERY_QUANTITY_MISSING", "severity": "medium",
            "title": "Delivery quantity has not been recorded",
            "detail": "The case does not contain a confirmed delivered quantity.",
            "difference": None, "recommended_action": "Attach or review proof of delivery."
        }],
        status="Needs review",
    )
    draft = build_followup_draft(case, today=date(2026, 12, 19))
    body = draft["body"].lower()
    assert "delivery" in body
    assert "proof" in body or "grn" in body or "goods receipt" in body
    assert "share" in body


def test_missing_document_not_requested_when_delivery_proof_already_attached():
    # delivery qty missing code may exist, but if proof attached we should not ask to "share delivery proof"
    doc = SimpleNamespace(document_type="delivery_proof")
    case = make_case(
        delivered_quantity=None,
        documents=[doc],
        issues=[{
            "code": "DELIVERY_QUANTITY_MISSING", "severity": "medium",
            "title": "Delivery quantity has not been recorded",
            "detail": "The case does not contain a confirmed delivered quantity.",
            "difference": None, "recommended_action": "Attach or review proof of delivery."
        }],
        status="Needs review",
    )
    draft = build_followup_draft(case, today=date(2026, 12, 19))
    # should not ask to share delivery proof since it's already attached
    assert "please share the delivery proof" not in draft["body"].lower()


def test_multiple_issues_combined_into_one_coherent_draft():
    case = make_case(
        # amount mismatch + overdue + missing evidence
        delivered_quantity=None,
        documents=[],
        due_date=date(2026, 12, 2),
        issues=[
            {"code": "AMOUNT_MISMATCH", "severity": "high", "title": "Invoice and purchase order amounts differ", "detail": "x", "difference": 20000.0, "recommended_action": "x"},
            {"code": "DELIVERY_QUANTITY_MISSING", "severity": "medium", "title": "Delivery quantity has not been recorded", "detail": "x", "difference": None, "recommended_action": "x"},
        ],
        status="Needs review",
    )
    draft = build_followup_draft(case, today=date(2026, 12, 19))
    body = draft["body"].lower()
    assert "₹20,000" in draft["body"]
    assert "overdue" in body
    assert "delivery" in body
    # one coherent message (single greeting/signoff)
    assert body.count("hello ") == 1
    assert body.count("regards,") == 1
    # has multiple findings
    assert len(draft["findings"]) >= 3


def test_fully_paid_invoice_does_not_generate_payment_demand():
    case = make_case(status="Paid", outstanding_amount=0.0, amount_received=200000.0)
    draft = build_followup_draft(case, today=date(2026, 12, 19))
    body = draft["body"].lower()
    assert "payment received" in draft["subject"].lower() or "fully settled" in body
    assert "expected payment date" not in body
    assert "outstanding balance of ₹2,00,000" not in draft["body"]
    assert "reminder" not in body


def test_matching_invoice_and_po_no_discrepancy_language():
    case = make_case(
        invoice_amount=85000.0, po_amount=85000.0, outstanding_amount=85000.0,
        issues=[], status="Overdue", due_date=date(2026, 12, 10),
    )
    draft = build_followup_draft(case, today=date(2026, 12, 19))
    body = draft["body"].lower()
    assert "mismatch" not in body
    assert "discrepancy" not in body
    assert "₹85,000" in draft["body"]


def test_indian_currency_formatting_rupee_and_grouping():
    case = make_case(
        invoice_amount=1234567.0, po_amount=1000000.0, outstanding_amount=1234567.0,
        issues=[{"code": "AMOUNT_MISMATCH", "severity": "high", "title": "Invoice and purchase order amounts differ", "detail": "x", "difference": 234567.0, "recommended_action": "x"}],
        status="Needs review",
    )
    draft = build_followup_draft(case, today=date(2026, 12, 19))
    # Indian grouping: 12,34,567
    assert "₹12,34,567" in draft["body"]
    assert "₹10,00,000" in draft["body"]
    assert "₹2,34,567" in draft["body"]


def test_acme_reference_scenario_acceptance():
    """Acceptance scenario from the task (not hardcoded in app)."""
    case = make_case(
        buyer_name="Acme Retail Pvt. Ltd.",
        invoice_number="INV-1042",
        po_number="PO-7781",
        invoice_amount=200000.0,
        po_amount=180000.0,
        invoiced_quantity=100.0,
        ordered_quantity=100.0,
        delivered_quantity=100.0,
        amount_received=0.0,
        outstanding_amount=200000.0,
        due_date=date(2026, 12, 2),
        status="Needs review",
        issues=[{
            "code": "AMOUNT_MISMATCH", "severity": "high",
            "title": "Invoice and purchase order amounts differ",
            "detail": "Invoice is ₹2,00,000.00; purchase order is ₹1,80,000.00.",
            "difference": 20000.0, "recommended_action": "Check..."
        }],
    )
    draft = build_followup_draft(case, today=date(2026, 12, 19))
    body = draft["body"].lower()

    # 1. 20,000 discrepancy
    assert "₹20,000" in draft["body"]
    # 2. quantities match
    assert "quantities match" in body
    assert "100" in draft["body"]
    # 3. clarification and supporting documentation required
    assert "clarif" in body
    assert "supporting" in body
    # 4. overdue
    assert "overdue" in body
    assert "02 dec 2026" in body
    # 5. expected payment timeline once discrepancy clarified
    assert "expected payment date" in body
    assert "once" in body

    # Must reference correct IDs
    assert "INV-1042" in draft["body"]
    assert "PO-7781" in draft["body"]
    # No fabricated payment claim
    assert "payment has been received" not in body
    # Professional / not aggressive
    assert "legal action" not in body
    assert "immediately" not in body
