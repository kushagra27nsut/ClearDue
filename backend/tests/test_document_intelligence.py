from datetime import date
from types import SimpleNamespace

from app.services.document_intelligence import DocumentExtraction, apply_extraction_to_case


def make_case(**overrides):
    values = {
        "buyer_name": "Existing Buyer",
        "invoice_number": "INV-OLD",
        "invoice_date": None,
        "due_date": date(2026, 12, 30),
        "invoice_amount": 5000.0,
        "po_number": "PO-OLD",
        "po_amount": 5000.0,
        "invoiced_quantity": 5.0,
        "ordered_quantity": 5.0,
        "delivered_quantity": None,
    }
    values.update(overrides)
    return SimpleNamespace(**values)


def test_invoice_extraction_applies_only_invoice_fields_and_inr_amount():
    case = make_case()
    extraction = DocumentExtraction(
        detected_document_type="invoice",
        buyer_name="Acme Retail Pvt Ltd",
        invoice_number="INV-1042",
        purchase_order_number="PO-7781",
        invoice_date="2026-11-18",
        due_date="2026-12-02",
        invoice_total=200000,
        quantity=100,
        unit_of_measure="pieces",
        currency="INR",
        confidence="high",
    ).model_dump()

    applied = apply_extraction_to_case(case, "invoice", extraction)

    assert case.buyer_name == "Acme Retail Pvt Ltd"
    assert case.invoice_number == "INV-1042"
    assert case.po_number == "PO-7781"
    assert case.invoice_date == date(2026, 11, 18)
    assert case.due_date == date(2026, 12, 2)
    assert case.invoice_amount == 200000
    assert case.invoiced_quantity == 100
    assert "Invoice amount" in applied
    assert case.po_amount == 5000.0


def test_purchase_order_extraction_does_not_apply_non_inr_amount():
    case = make_case()
    extraction = {
        "buyer_name": "Acme Retail Pvt Ltd",
        "purchase_order_number": "PO-7781",
        "purchase_order_total": 1200,
        "quantity": 100,
        "currency": "USD",
    }

    applied = apply_extraction_to_case(case, "purchase_order", extraction)

    assert case.po_number == "PO-7781"
    assert case.ordered_quantity == 100
    assert case.po_amount == 5000.0
    assert "PO amount" not in applied


def test_delivery_proof_only_updates_delivered_quantity():
    case = make_case()
    extraction = {"quantity": 80, "unit_of_measure": "pieces"}

    applied = apply_extraction_to_case(case, "delivery_proof", extraction)

    assert case.delivered_quantity == 80
    assert case.invoice_amount == 5000.0
    assert applied == ["Delivered quantity"]


def test_invalid_date_and_missing_fields_are_not_applied():
    case = make_case()
    extraction = {"invoice_date": "18/11/2026", "invoice_total": None, "currency": "INR"}

    applied = apply_extraction_to_case(case, "invoice", extraction)

    assert case.invoice_date is None
    assert applied == []


def test_other_document_type_never_updates_financial_case_fields():
    case = make_case()
    extraction = {"invoice_total": 500, "quantity": 100, "currency": "INR"}

    applied = apply_extraction_to_case(case, "other", extraction)

    assert applied == []
    assert case.invoice_amount == 5000.0


def test_missing_extracted_values_remain_null_in_schema():
    result = DocumentExtraction(detected_document_type="invoice")
    assert result.invoice_total is None
    assert result.quantity is None
    assert result.uncertain_fields == []


def test_gemini_extraction_requires_api_key(monkeypatch, tmp_path):
    import pytest
    from app.services.document_intelligence import DocumentIntelligenceUnavailable, extract_document_fields

    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    with pytest.raises(DocumentIntelligenceUnavailable, match="GEMINI_API_KEY"):
        extract_document_fields(tmp_path / "invoice.txt", "invoice")
