from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime
from typing import Any, Iterable
from zoneinfo import ZoneInfo

from .reconciliation import MONEY_TOLERANCE


# Initial product assumptions (centralized/configurable) ? not industry-standard risk thresholds.
EXPOSURE_BANDS = [
    (25_000, 4),
    (100_000, 8),
    (500_000, 12),
    (1_000_000, 16),
    (float("inf"), 20),
]
MAX_OVERDUE_POINTS = 40
MAX_EXPOSURE_POINTS = 20
MAX_AMOUNT_MISMATCH_POINTS = 20
MAX_QUANTITY_POINTS = 10
MAX_MISSING_EVIDENCE_POINTS = 10
MAX_TOTAL_POINTS = 100

HIGH_PRIORITY_MIN = 60
MEDIUM_PRIORITY_MIN = 30

QUANTITY_ISSUE_CODES = {"QUANTITY_ABOVE_PO", "BILLED_ABOVE_DELIVERED"}
MISSING_EVIDENCE_CODES = {"DELIVERY_QUANTITY_MISSING"}
AMOUNT_MISMATCH_CODES = {"AMOUNT_MISMATCH"}


def _today_ist(today: date | None = None) -> date:
    return today or datetime.now(ZoneInfo("Asia/Kolkata")).date()


def _issue_codes(case: Any) -> set[str]:
    return {str(i.get("code", "")) for i in (getattr(case, "issues", None) or [])}


def _is_paid_or_zero_outstanding(case: Any) -> bool:
    outstanding = float(getattr(case, "outstanding_amount", 0) or 0)
    status = str(getattr(case, "status", "") or "")
    return status == "Paid" or outstanding <= MONEY_TOLERANCE


def _days_overdue(case: Any, today: date) -> int:
    due = getattr(case, "due_date", None)
    if due is None:
        return 0
    outstanding = float(getattr(case, "outstanding_amount", 0) or 0)
    if outstanding <= MONEY_TOLERANCE:
        return 0
    delta = (today - due).days
    return delta if delta > 0 else 0


def score_overdue(days_overdue: int) -> tuple[int, str]:
    if days_overdue <= 0:
        return 0, "Not overdue (or no outstanding balance)."
    if days_overdue <= 7:
        return 10, f"{days_overdue} day(s) overdue (1-7 day band)."
    if days_overdue <= 15:
        return 20, f"{days_overdue} days overdue (8-15 day band)."
    if days_overdue <= 30:
        return 30, f"{days_overdue} days overdue (16-30 day band)."
    return 40, f"{days_overdue} days overdue (more than 30 days)."


def score_exposure(outstanding_amount: float) -> tuple[int, str]:
    amount = max(float(outstanding_amount or 0), 0.0)
    if amount <= MONEY_TOLERANCE:
        return 0, "No outstanding balance (no exposure)."
    for upper, points in EXPOSURE_BANDS:
        if amount <= upper:
            if upper == float("inf"):
                label = "Above ?10,00,000"
            elif upper == 25_000:
                label = "Up to ?25,000"
            elif upper == 100_000:
                label = "?25,001-?1,00,000"
            elif upper == 500_000:
                label = "?1,00,001-?5,00,000"
            else:
                label = "?5,00,001-?10,00,000"
            return points, f"Outstanding balance ?{amount:,.2f} ({label} band)."
    return 20, f"Outstanding balance ?{amount:,.2f} (highest exposure band)."  # defensive


def score_amount_mismatch(codes: set[str]) -> tuple[int, str]:
    if codes & AMOUNT_MISMATCH_CODES:
        return MAX_AMOUNT_MISMATCH_POINTS, "Unresolved invoice/PO amount mismatch finding present."
    return 0, "No unresolved invoice/PO amount mismatch."


def score_quantity_discrepancy(codes: set[str]) -> tuple[int, str]:
    matched = sorted(codes & QUANTITY_ISSUE_CODES)
    if matched:
        return MAX_QUANTITY_POINTS, f"Unresolved quantity discrepancy finding present ({', '.join(matched)})."
    return 0, "No unresolved quantity discrepancy."


def score_missing_evidence(codes: set[str]) -> tuple[int, str]:
    # Only award when reconciliation indicates missing evidence (actual finding).
    if codes & MISSING_EVIDENCE_CODES:
        return MAX_MISSING_EVIDENCE_POINTS, "Missing supporting evidence (delivery quantity/proof not confirmed)."
    return 0, "No missing supporting-evidence finding."


def priority_category(score: int) -> str:
    if score >= HIGH_PRIORITY_MIN:
        return "HIGH"
    if score >= MEDIUM_PRIORITY_MIN:
        return "MEDIUM"
    return "LOW"


def build_recommended_actions(case: Any, codes: set[str], *, days_overdue: int, today: date) -> list[str]:
    actions: list[str] = []
    outstanding = float(getattr(case, "outstanding_amount", 0) or 0)
    amount_received = float(getattr(case, "amount_received", 0) or 0)
    has_material_discrepancy = bool(codes & (AMOUNT_MISMATCH_CODES | QUANTITY_ISSUE_CODES))
    has_missing = bool(codes & MISSING_EVIDENCE_CODES)

    if codes & AMOUNT_MISMATCH_CODES:
        actions.append("Contact the buyer to clarify the invoice/PO amount difference and request supporting documentation (amended PO/revised invoice or written approval).")
    if codes & QUANTITY_ISSUE_CODES:
        actions.append("Verify billed/ordered/delivered quantities and obtain supporting delivery documentation or a corrected invoice before collection.")
    if has_missing:
        actions.append("Request and verify the missing delivery proof / goods receipt note and confirm the delivered quantity.")

    if amount_received > MONEY_TOLERANCE and outstanding > MONEY_TOLERANCE:
        actions.append(f"Confirm the remaining outstanding balance (?{outstanding:,.2f}) and request a settlement timeline for the balance.")

    if days_overdue > 0 and outstanding > MONEY_TOLERANCE:
        if has_material_discrepancy or has_missing:
            actions.append("After clarification/evidence is received, request an expected payment date for the outstanding balance.")
        else:
            actions.append("Send a payment follow-up and request an expected payment date for the overdue balance.")

    if not actions and outstanding > MONEY_TOLERANCE:
        actions.append("Monitor the due date and send a polite payment-status follow-up if payment is not received.")
    return actions


def build_reason(case: Any, components: dict, *, days_overdue: int, codes: set[str]) -> str:
    reasons = []
    if days_overdue > 0:
        reasons.append(f"{days_overdue} day(s) overdue")
    if codes & AMOUNT_MISMATCH_CODES:
        reasons.append("invoice/PO amount mismatch")
    if codes & QUANTITY_ISSUE_CODES:
        reasons.append("quantity discrepancy")
    if codes & MISSING_EVIDENCE_CODES:
        reasons.append("missing supporting evidence")
    outstanding = float(getattr(case, "outstanding_amount", 0) or 0)
    if not reasons and outstanding > MONEY_TOLERANCE:
        reasons.append("outstanding balance needs monitoring")
    if not reasons:
        return "No active collection risk factors."
    # make main reason concise
    if len(reasons) == 1:
        return reasons[0].capitalize() + "."
    return "Combined: " + ", ".join(reasons) + "."


def score_case(case: Any, today: date | None = None) -> dict:
    today = _today_ist(today)
    outstanding = float(getattr(case, "outstanding_amount", 0) or 0)
    codes = _issue_codes(case)
    days_overdue = _days_overdue(case, today)

    overdue_points, overdue_reason = score_overdue(days_overdue)
    exposure_points, exposure_reason = score_exposure(outstanding)
    amount_points, amount_reason = score_amount_mismatch(codes)
    quantity_points, quantity_reason = score_quantity_discrepancy(codes)
    evidence_points, evidence_reason = score_missing_evidence(codes)

    total = overdue_points + exposure_points + amount_points + quantity_points + evidence_points
    # defensive clamp (should never exceed 100 by construction)
    total = min(total, MAX_TOTAL_POINTS)
    category = priority_category(total)

    components = {
        "overdue": {"points": overdue_points, "max_points": MAX_OVERDUE_POINTS, "reason": overdue_reason, "days_overdue": days_overdue},
        "outstanding_exposure": {"points": exposure_points, "max_points": MAX_EXPOSURE_POINTS, "reason": exposure_reason, "outstanding_amount": round(outstanding, 2)},
        "amount_mismatch": {"points": amount_points, "max_points": MAX_AMOUNT_MISMATCH_POINTS, "reason": amount_reason},
        "quantity_discrepancy": {"points": quantity_points, "max_points": MAX_QUANTITY_POINTS, "reason": quantity_reason},
        "missing_evidence": {"points": evidence_points, "max_points": MAX_MISSING_EVIDENCE_POINTS, "reason": evidence_reason},
    }

    recommended_actions = build_recommended_actions(case, codes, days_overdue=days_overdue, today=today)
    reason = build_reason(case, components, days_overdue=days_overdue, codes=codes)

    return {
        "case_id": getattr(case, "id", None),
        "buyer_name": getattr(case, "buyer_name", None),
        "invoice_number": getattr(case, "invoice_number", None),
        "po_number": getattr(case, "po_number", None),
        "due_date": getattr(case, "due_date", None),
        "status": getattr(case, "status", None),
        "outstanding_amount": round(outstanding, 2),
        "days_overdue": days_overdue,
        "priority_score": total,
        "max_score": MAX_TOTAL_POINTS,
        "priority_category": category,
        "score_breakdown": components,
        "reason": reason,
        "recommended_actions": recommended_actions,
    }


def is_queue_eligible(case: Any) -> bool:
    """Eligible = unpaid case with outstanding balance. Resolved-but-unpaid stays eligible unless truly terminal/paid."""
    if _is_paid_or_zero_outstanding(case):
        return False
    status = str(getattr(case, "status", "") or "")
    # No other terminal statuses exist in current app; keep hook explicit.
    terminal_statuses = {"Paid"}
    if status in terminal_statuses:
        return False
    return True


def build_action_queue(cases: Iterable[Any], today: date | None = None, limit: int | None = 5) -> list[dict]:
    today = _today_ist(today)
    scored = [score_case(c, today=today) for c in cases if is_queue_eligible(c)]
    scored.sort(key=lambda x: (
        -int(x["priority_score"]),
        -int(x["days_overdue"]),
        -float(x["outstanding_amount"]),
        x["due_date"] or date.max,
        int(x["case_id"] or 0),
    ))
    if limit is None:
        return scored
    if limit < 0:
        limit = 0
    return scored[:limit]
