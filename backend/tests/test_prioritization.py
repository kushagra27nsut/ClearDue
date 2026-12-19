from datetime import date
from types import SimpleNamespace

from app.services.prioritization import (
    build_action_queue,
    is_queue_eligible,
    priority_category,
    score_case,
    score_exposure,
    score_overdue,
)


def make_case(**overrides):
    data = {
        "id": 1,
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


def issue(code, **extra):
    base = {"code": code, "severity": "high", "title": code, "detail": code, "difference": None, "recommended_action": ""}
    base.update(extra)
    return base


# 1. Overdue scoring boundaries
def test_overdue_scoring_boundaries():
    assert score_overdue(0)[0] == 0
    assert score_overdue(-3)[0] == 0
    assert score_overdue(1)[0] == 10
    assert score_overdue(7)[0] == 10
    assert score_overdue(8)[0] == 20
    assert score_overdue(15)[0] == 20
    assert score_overdue(16)[0] == 30
    assert score_overdue(30)[0] == 30
    assert score_overdue(31)[0] == 40
    assert score_overdue(90)[0] == 40


# 2. Outstanding exposure scoring boundaries
def test_exposure_scoring_boundaries():
    assert score_exposure(0)[0] == 0
    assert score_exposure(1.01)[0] == 4  # above MONEY_TOLERANCE (1.00)
    assert score_exposure(25000)[0] == 4
    assert score_exposure(25000.01)[0] == 8
    assert score_exposure(100000)[0] == 8
    assert score_exposure(100000.01)[0] == 12
    assert score_exposure(500000)[0] == 12
    assert score_exposure(500000.01)[0] == 16
    assert score_exposure(1000000)[0] == 16
    assert score_exposure(1000000.01)[0] == 20
    assert score_exposure(5000000)[0] == 20


# 3. Unresolved invoice/PO mismatch
def test_unresolved_amount_mismatch_scores_20():
    case = make_case(issues=[issue("AMOUNT_MISMATCH")], status="Needs review")
    scored = score_case(case, today=date(2026, 12, 19))
    assert scored["score_breakdown"]["amount_mismatch"]["points"] == 20
    assert scored["score_breakdown"]["amount_mismatch"]["max_points"] == 20


# 4. Quantity mismatch
def test_quantity_mismatch_scores_10_for_actual_codes():
    case = make_case(issues=[issue("QUANTITY_ABOVE_PO")], status="Needs review")
    scored = score_case(case, today=date(2026, 12, 19))
    assert scored["score_breakdown"]["quantity_discrepancy"]["points"] == 10

    case2 = make_case(issues=[issue("BILLED_ABOVE_DELIVERED")], status="Needs review")
    scored2 = score_case(case2, today=date(2026, 12, 19))
    assert scored2["score_breakdown"]["quantity_discrepancy"]["points"] == 10


# 5. Missing supporting evidence
def test_missing_supporting_evidence_scores_10():
    case = make_case(issues=[issue("DELIVERY_QUANTITY_MISSING")], status="Needs review")
    scored = score_case(case, today=date(2026, 12, 19))
    assert scored["score_breakdown"]["missing_evidence"]["points"] == 10


# 6. Matching invoice and PO amounts (no mismatch finding)
def test_matching_invoice_po_has_no_amount_mismatch_points():
    case = make_case(invoice_amount=100000.0, po_amount=100000.0, outstanding_amount=100000.0, issues=[], status="Overdue")
    scored = score_case(case, today=date(2026, 12, 19))
    assert scored["score_breakdown"]["amount_mismatch"]["points"] == 0


# 7. Matching quantities (no quantity finding)
def test_matching_quantities_has_no_quantity_points():
    case = make_case(invoiced_quantity=100, ordered_quantity=100, delivered_quantity=100, issues=[], status="Overdue")
    scored = score_case(case, today=date(2026, 12, 19))
    assert scored["score_breakdown"]["quantity_discrepancy"]["points"] == 0


# 8. Fully paid case exclusion
def test_fully_paid_case_excluded():
    case = make_case(status="Paid", outstanding_amount=0.0, amount_received=200000.0)
    assert is_queue_eligible(case) is False
    assert build_action_queue([case], today=date(2026, 12, 19)) == []


# 9. Zero outstanding balance exclusion
def test_zero_outstanding_excluded_even_if_not_marked_paid():
    case = make_case(status="Awaiting payment", outstanding_amount=0.0, amount_received=200000.0)
    assert is_queue_eligible(case) is False


# 10. Partial payment
def test_partial_payment_uses_outstanding_balance_and_scores_exposure():
    case = make_case(invoice_amount=126000.0, amount_received=25000.0, outstanding_amount=101000.0,
                     po_amount=126000.0, issues=[], status="Overdue", due_date=date(2026, 12, 10))
    scored = score_case(case, today=date(2026, 12, 19))
    assert scored["outstanding_amount"] == 101000.0
    # 101001-500000? 101000 is in 100001-500000 band => 12 points
    assert scored["score_breakdown"]["outstanding_exposure"]["points"] == 12
    assert "remaining outstanding balance" in " ".join(scored["recommended_actions"]).lower()


# 11. Combined reconciliation problems
def test_combined_reconciliation_problems_sum_without_double_counting():
    case = make_case(
        issues=[issue("AMOUNT_MISMATCH"), issue("QUANTITY_ABOVE_PO"), issue("DELIVERY_QUANTITY_MISSING")],
        status="Needs review",
        due_date=date(2026, 12, 2),  # 17 days overdue => 30
        outstanding_amount=200000.0,
    )
    scored = score_case(case, today=date(2026, 12, 19))
    bd = scored["score_breakdown"]
    assert bd["overdue"]["points"] == 30
    assert bd["outstanding_exposure"]["points"] == 12
    assert bd["amount_mismatch"]["points"] == 20
    assert bd["quantity_discrepancy"]["points"] == 10
    assert bd["missing_evidence"]["points"] == 10
    assert scored["priority_score"] == 82
    assert scored["priority_category"] == "HIGH"
    # no double counting: adding duplicate issue code should not change score
    case_dup = make_case(issues=[issue("AMOUNT_MISMATCH"), issue("AMOUNT_MISMATCH")], status="Needs review", due_date=date(2026, 12, 2), outstanding_amount=200000.0)
    scored_dup = score_case(case_dup, today=date(2026, 12, 19))
    assert scored_dup["score_breakdown"]["amount_mismatch"]["points"] == 20


# 12. Queue ranking order
def test_queue_ranking_order():
    # highest score first
    high = make_case(id=1, invoice_number="INV-HIGH", due_date=date(2026, 11, 1), outstanding_amount=200000.0,
                     issues=[issue("AMOUNT_MISMATCH")], status="Needs review")
    medium = make_case(id=2, invoice_number="INV-MED", due_date=date(2026, 12, 10), outstanding_amount=64000.0,
                       issues=[], status="Overdue")
    low = make_case(id=3, invoice_number="INV-LOW", due_date=date(2026, 12, 26), outstanding_amount=20000.0,
                    issues=[], status="Awaiting payment")
    ranked = build_action_queue([low, medium, high], today=date(2026, 12, 19), limit=None)
    assert [r["invoice_number"] for r in ranked] == ["INV-HIGH", "INV-MED", "INV-LOW"]


# 13. Stable tie-breaking
def test_stable_tie_breaking():
    base = dict(due_date=date(2026, 12, 10), outstanding_amount=64000.0, po_amount=64000.0,
                invoice_amount=64000.0, issues=[], status="Overdue", amount_received=0.0)
    a = make_case(id=10, invoice_number="INV-A", **base)
    b = make_case(id=2, invoice_number="INV-B", **base)
    c = make_case(id=7, invoice_number="INV-C", **base)
    ranked = build_action_queue([a, c, b], today=date(2026, 12, 19), limit=None)
    # same score, same overdue days, same outstanding, same due date => case ID asc
    assert [r["case_id"] for r in ranked] == [2, 7, 10]


# 14. Priority category boundaries
def test_priority_category_boundaries():
    assert priority_category(0) == "LOW"
    assert priority_category(29) == "LOW"
    assert priority_category(30) == "MEDIUM"
    assert priority_category(59) == "MEDIUM"
    assert priority_category(60) == "HIGH"
    assert priority_category(100) == "HIGH"


# 15. Recalculation after case changes
def test_recalculation_after_case_changes():
    case = make_case(issues=[issue("AMOUNT_MISMATCH")], status="Needs review", due_date=date(2026, 12, 2), outstanding_amount=200000.0)
    before = score_case(case, today=date(2026, 12, 19))
    assert before["priority_score"] == 62

    # Resolve discrepancy and record payment
    case.issues = []
    case.status = "Paid"
    case.amount_received = 200000.0
    case.outstanding_amount = 0.0
    after = score_case(case, today=date(2026, 12, 19))
    assert after["priority_score"] == 0
    assert is_queue_eligible(case) is False
    assert build_action_queue([case], today=date(2026, 12, 19)) == []


# 16. Acme Retail acceptance scenario
def test_acme_retail_acceptance_scenario():
    case = make_case(
        id=1,
        buyer_name="Acme Retail Pvt. Ltd.",
        invoice_number="INV-1042",
        po_number="PO-7781",
        invoice_amount=200000.0,
        po_amount=180000.0,
        outstanding_amount=200000.0,
        due_date=date(2026, 12, 2),
        invoiced_quantity=100.0,
        ordered_quantity=100.0,
        delivered_quantity=100.0,
        amount_received=0.0,
        status="Needs review",
        issues=[issue("AMOUNT_MISMATCH", difference=20000.0)],
    )
    scored = score_case(case, today=date(2026, 12, 19))
    bd = scored["score_breakdown"]
    assert bd["overdue"]["points"] == 30
    assert bd["overdue"]["max_points"] == 40
    assert bd["outstanding_exposure"]["points"] == 12
    assert bd["outstanding_exposure"]["max_points"] == 20
    assert bd["amount_mismatch"]["points"] == 20
    assert bd["quantity_discrepancy"]["points"] == 0
    assert bd["missing_evidence"]["points"] == 0
    assert scored["priority_score"] == 62
    assert scored["priority_category"] == "HIGH"
    assert scored["days_overdue"] == 17

    # queue should include it as top item
    queue = build_action_queue([case], today=date(2026, 12, 19), limit=5)
    assert len(queue) == 1
    assert queue[0]["invoice_number"] == "INV-1042"
    assert queue[0]["priority_score"] == 62


def test_queue_excludes_paid_but_includes_unpaid_resolved_and_awaiting():
    paid = make_case(id=1, status="Paid", outstanding_amount=0.0, amount_received=100.0)
    resolved_unpaid = make_case(id=2, status="Resolved ? verify payment", outstanding_amount=50000.0, amount_received=0.0, issues=[], due_date=date(2026, 12, 20))
    awaiting = make_case(id=3, status="Awaiting payment", outstanding_amount=30000.0, amount_received=0.0, issues=[], due_date=date(2026, 12, 25))
    queue = build_action_queue([paid, resolved_unpaid, awaiting], today=date(2026, 12, 19), limit=None)
    ids = [r["case_id"] for r in queue]
    assert 1 not in ids
    assert 2 in ids
    assert 3 in ids


def test_no_points_for_missing_evidence_when_no_finding():
    case = make_case(issues=[], delivered_quantity=100.0, status="Overdue")
    scored = score_case(case, today=date(2026, 12, 19))
    assert scored["score_breakdown"]["missing_evidence"]["points"] == 0


def test_overdue_points_not_awarded_for_paid_or_zero_outstanding():
    case = make_case(status="Paid", outstanding_amount=0.0, amount_received=200000.0, due_date=date(2026, 1, 1))
    scored = score_case(case, today=date(2026, 12, 19))
    assert scored["score_breakdown"]["overdue"]["points"] == 0
    assert scored["days_overdue"] == 0
