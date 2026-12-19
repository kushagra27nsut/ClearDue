from __future__ import annotations

from datetime import date, datetime, timezone
from typing import Any
from zoneinfo import ZoneInfo


MONEY_TOLERANCE = 1.00
QUANTITY_TOLERANCE = 0.0001


def reconcile_case(data: Any, today: date | None = None) -> dict:
    """Apply transparent business rules; this is deliberately not an AI decision."""
    today = today or datetime.now(ZoneInfo("Asia/Kolkata")).date()
    issues: list[dict] = []

    invoice_amount = float(data.invoice_amount)
    po_amount = float(data.po_amount)
    invoiced_quantity = float(data.invoiced_quantity)
    ordered_quantity = float(data.ordered_quantity)
    amount_received = float(data.amount_received)
    delivered_quantity = None if data.delivered_quantity is None else float(data.delivered_quantity)

    if abs(invoice_amount - po_amount) > MONEY_TOLERANCE:
        issues.append({
            "code": "AMOUNT_MISMATCH",
            "severity": "high",
            "title": "Invoice and purchase order amounts differ",
            "detail": f"Invoice is ₹{invoice_amount:,.2f}; purchase order is ₹{po_amount:,.2f}.",
            "difference": round(invoice_amount - po_amount, 2),
            "recommended_action": "Check approved price changes, taxes, freight and amendments against the purchase order before following up for payment.",
        })

    if invoiced_quantity - ordered_quantity > QUANTITY_TOLERANCE:
        issues.append({
            "code": "QUANTITY_ABOVE_PO",
            "severity": "high",
            "title": "Invoiced quantity exceeds ordered quantity",
            "detail": f"Invoice quantity is {invoiced_quantity:g}; purchase order quantity is {ordered_quantity:g}.",
            "difference": round(invoiced_quantity - ordered_quantity, 4),
            "recommended_action": "Verify the purchase order amendment or correct the billed quantity before requesting payment.",
        })

    if delivered_quantity is None:
        issues.append({
            "code": "DELIVERY_QUANTITY_MISSING",
            "severity": "medium",
            "title": "Delivery quantity has not been recorded",
            "detail": "The case does not contain a confirmed delivered quantity.",
            "difference": None,
            "recommended_action": "Attach or review proof of delivery and record the confirmed delivered quantity.",
        })
    elif invoiced_quantity - delivered_quantity > QUANTITY_TOLERANCE:
        issues.append({
            "code": "BILLED_ABOVE_DELIVERED",
            "severity": "high",
            "title": "Invoiced quantity exceeds delivered quantity",
            "detail": f"Invoice quantity is {invoiced_quantity:g}; recorded delivered quantity is {delivered_quantity:g}.",
            "difference": round(invoiced_quantity - delivered_quantity, 4),
            "recommended_action": "Verify the proof of delivery and resolve the quantity difference with the buyer before requesting payment.",
        })

    outstanding = max(invoice_amount - amount_received, 0.0)
    is_overdue = outstanding > MONEY_TOLERANCE and data.due_date < today
    days_overdue = (today - data.due_date).days if is_overdue else 0

    if outstanding <= MONEY_TOLERANCE:
        status = "Paid"
        priority = "Low"
    elif issues:
        status = "Needs review"
        priority = "High" if any(i["severity"] == "high" for i in issues) else "Medium"
    elif is_overdue:
        status = "Overdue"
        priority = "High" if days_overdue >= 14 else "Medium"
    else:
        status = "Awaiting payment"
        priority = "Medium" if (data.due_date - today).days <= 7 else "Low"

    return {
        "issues": issues,
        "status": status,
        "priority": priority,
        "outstanding_amount": round(outstanding, 2),
        "is_overdue": is_overdue,
        "days_overdue": days_overdue,
        "reconciled_at": datetime.now(timezone.utc),
    }


def _format_inr(amount: float) -> str:
    """Format a number as Indian rupees with lakh/crore grouping (deterministic)."""
    value = round(float(amount) + 1e-9, 2)
    sign = "-" if value < 0 else ""
    value = abs(value)
    whole = int(value)
    decimals = round((value - whole) * 100)
    if decimals == 100:
        whole += 1
        decimals = 0
    s = str(whole)
    if len(s) > 3:
        last3 = s[-3:]
        rest = s[:-3]
        # group rest in 2s from right
        parts = []
        while len(rest) > 2:
            parts.insert(0, rest[-2:])
            rest = rest[:-2]
        if rest:
            parts.insert(0, rest)
        s = ",".join(parts) + "," + last3
    if decimals:
        return f"{sign}\u20b9{s}.{decimals:02d}"
    return f"{sign}\u20b9{s}"


def _format_qty(value: float | int | None) -> str:
    if value is None:
        return "not recorded"
    n = float(value)
    if n.is_integer():
        return str(int(n))
    return f"{n:g}"


def _issue_codes(case: Any) -> set[str]:
    return {str(i.get("code", "")) for i in (getattr(case, "issues", None) or [])}


def _has_document_type(case: Any, doc_type: str) -> bool:
    for doc in (getattr(case, "documents", None) or []):
        dtype = getattr(doc, "document_type", None) if not isinstance(doc, dict) else doc.get("document_type")
        if dtype == doc_type:
            return True
    return False


def build_followup_draft(case: Any, today: date | None = None) -> dict:
    """Build a deterministic, context-aware follow-up draft from reconciliation facts.

    Financial figures and factual statements come only from case data / reconciliation
    results. The draft is for human review and is never sent automatically.
    """
    today = today or datetime.now(ZoneInfo("Asia/Kolkata")).date()
    outstanding = float(getattr(case, "outstanding_amount", 0) or 0)
    invoice_amount = float(getattr(case, "invoice_amount", 0) or 0)
    po_amount = float(getattr(case, "po_amount", 0) or 0)
    amount_received = float(getattr(case, "amount_received", 0) or 0)
    invoiced_qty = getattr(case, "invoiced_quantity", None)
    ordered_qty = getattr(case, "ordered_quantity", None)
    delivered_qty = getattr(case, "delivered_quantity", None)
    issues = list(getattr(case, "issues", None) or [])
    codes = _issue_codes(case)
    due_date = getattr(case, "due_date", None)
    is_overdue = bool(due_date and outstanding > MONEY_TOLERANCE and due_date < today)
    has_discrepancy = bool(codes - {"DELIVERY_QUANTITY_MISSING"})  # missing evidence is not a value discrepancy
    has_missing_evidence = "DELIVERY_QUANTITY_MISSING" in codes or (
        delivered_qty is None and not _has_document_type(case, "delivery_proof")
    )
    findings: list[str] = []

    # Fully paid: no payment-demand reminder.
    if getattr(case, "status", "") == "Paid" or outstanding <= MONEY_TOLERANCE:
        body = (
            f"Hello {case.buyer_name} team,\n\n"
            f"Our records indicate that invoice {case.invoice_number} (PO {case.po_number}) for {_format_inr(invoice_amount)} "
            f"has been fully settled. Thank you.\n\n"
            f"If your records differ, please reply with the relevant payment details so we can reconcile them.\n\n"
            f"Regards,\nAccounts Receivable Team"
        )
        return {
            "subject": f"Payment received confirmation ? invoice {case.invoice_number}",
            "body": body,
            "rationale": "The recorded outstanding balance is zero. This is a confirmation draft, not a payment-demand reminder. Verify against bank/accounting records before sending.",
            "findings": ["Invoice recorded as fully paid (no outstanding balance)."],
        }

    # Build factual finding lines (used in body and surfaced to UI).
    amount_mismatch = None
    if "AMOUNT_MISMATCH" in codes:
        diff = abs(invoice_amount - po_amount)
        amount_mismatch = diff
        direction = "higher than" if invoice_amount > po_amount else "lower than"
        findings.append(
            f"Invoice/PO amount mismatch: invoice {case.invoice_number} is {_format_inr(invoice_amount)} but PO {case.po_number} is {_format_inr(po_amount)} (difference {_format_inr(diff)}; invoice is {direction} PO)."
        )

    if "QUANTITY_ABOVE_PO" in codes:
        findings.append(
            f"Quantity mismatch: invoiced quantity ({_format_qty(invoiced_qty)}) exceeds ordered quantity ({_format_qty(ordered_qty)})."
        )

    if "BILLED_ABOVE_DELIVERED" in codes:
        findings.append(
            f"Quantity mismatch: invoiced quantity ({_format_qty(invoiced_qty)}) exceeds delivered quantity ({_format_qty(delivered_qty)})."
        )

    # Quantities match note when relevant to an amount mismatch (acceptance scenario).
    quantities_match = (
        invoiced_qty is not None and ordered_qty is not None and delivered_qty is not None
        and abs(float(invoiced_qty) - float(ordered_qty)) <= QUANTITY_TOLERANCE
        and abs(float(invoiced_qty) - float(delivered_qty)) <= QUANTITY_TOLERANCE
    )
    if amount_mismatch is not None and quantities_match:
        findings.append(
            f"Recorded quantities match: invoiced {_format_qty(invoiced_qty)}, ordered {_format_qty(ordered_qty)}, delivered {_format_qty(delivered_qty)}."
        )

    if has_missing_evidence:
        missing_bits = []
        if delivered_qty is None:
            missing_bits.append("confirmed delivered quantity")
        if not _has_document_type(case, "delivery_proof"):
            missing_bits.append("delivery proof / goods receipt note")
        # de-dup while preserving order
        seen = set()
        missing_bits = [x for x in missing_bits if not (x in seen or seen.add(x))]
        if missing_bits:
            findings.append("Missing supporting evidence: " + "; ".join(missing_bits) + ".")
        else:
            findings.append("Missing supporting evidence needed to confirm delivery/receipt.")

    if amount_received > MONEY_TOLERANCE:
        findings.append(
            f"Partial payment recorded: received {_format_inr(amount_received)} against invoice {_format_inr(invoice_amount)}; outstanding balance {_format_inr(outstanding)}."
        )
    else:
        findings.append(f"No payment recorded against this invoice; outstanding balance {_format_inr(outstanding)}.")

    if is_overdue and due_date:
        findings.append(f"Invoice is overdue: due date was {due_date.strftime('%d %b %Y')} (today {today.strftime('%d %b %Y')}).")
    elif due_date and outstanding > MONEY_TOLERANCE:
        findings.append(f"Payment due date: {due_date.strftime('%d %b %Y')}.")

    # Compose subject
    if has_discrepancy and is_overdue:
        subject = f"Action required ? invoice {case.invoice_number} (discrepancy & overdue)"
    elif has_discrepancy:
        subject = f"Clarification required ? invoice {case.invoice_number} / PO {case.po_number}"
    elif has_missing_evidence:
        subject = f"Supporting document requested ? invoice {case.invoice_number}"
    elif is_overdue:
        subject = f"Overdue payment reminder ? invoice {case.invoice_number}"
    else:
        subject = f"Payment status follow-up ? invoice {case.invoice_number}"

    # Compose body
    lines: list[str] = [f"Hello {case.buyer_name} team,", ""]
    lines.append(
        f"We are writing regarding invoice {case.invoice_number} (PO {case.po_number}) for {_format_inr(invoice_amount)}."
    )

    if amount_received > MONEY_TOLERANCE:
        lines.append(
            f"Our records show a partial payment of {_format_inr(amount_received)} received, leaving an outstanding balance of {_format_inr(outstanding)}."
        )
    else:
        lines.append(f"Our records show an outstanding balance of {_format_inr(outstanding)}.")

    lines.append("")
    lines.append("Our reconciliation review identified the following:")
    for f in findings:
        lines.append(f"- {f}")

    # Requested actions (specific)
    actions: list[str] = []
    if "AMOUNT_MISMATCH" in codes:
        actions.append(
            f"Please clarify the {_format_inr(abs(invoice_amount - po_amount))} difference between invoice {case.invoice_number} ({_format_inr(invoice_amount)}) and PO {case.po_number} ({_format_inr(po_amount)}), and share the relevant supporting documentation (such as an amended PO, revised invoice, or written approval for the price/tax/freight change)."
        )
    if "QUANTITY_ABOVE_PO" in codes:
        actions.append(
            f"Please confirm the correct ordered vs. invoiced quantity ({_format_qty(ordered_qty)} ordered vs. {_format_qty(invoiced_qty)} invoiced) and share a PO amendment or corrected invoice if applicable."
        )
    if "BILLED_ABOVE_DELIVERED" in codes:
        actions.append(
            f"Please confirm the delivered vs. invoiced quantity ({_format_qty(delivered_qty)} delivered vs. {_format_qty(invoiced_qty)} invoiced) and share delivery/GRN documentation or a corrected invoice as appropriate."
        )
    if has_missing_evidence:
        if not _has_document_type(case, "delivery_proof"):
            actions.append("Please share the delivery proof / goods receipt note (GRN) so we can confirm the delivered quantity.")
        elif delivered_qty is None:
            actions.append("Please confirm the delivered quantity and share supporting delivery documentation if available.")

    if is_overdue and (has_discrepancy or has_missing_evidence):
        actions.append(
            "Once the above discrepancy/evidence is clarified, please confirm the expected payment date for the outstanding balance."
        )
    elif is_overdue:
        actions.append(
            f"Please share the expected payment date for the outstanding balance of {_format_inr(outstanding)}."
        )
    elif not has_discrepancy and not has_missing_evidence:
        actions.append("Please share the expected payment date, or let us know if any information is needed from our side.")

    # Ensure we always ask for something specific
    if not actions:
        actions.append("Please reply with the requested clarification so we can resolve this promptly.")

    lines.append("")
    lines.append("Requested action:")
    for i, action in enumerate(actions, 1):
        if len(actions) == 1:
            lines.append(action)
        else:
            lines.append(f"{i}. {action}")

    lines.append("")
    lines.append("This is a reconciliation follow-up based on our records. Please reply if your records differ.")
    lines.append("")
    lines.append("Regards,")
    lines.append("Accounts Receivable Team")

    rationale_parts = []
    if has_discrepancy:
        rationale_parts.append("A reconciliation discrepancy is recorded, so the draft asks for clarification/supporting documents before requesting payment.")
    if has_missing_evidence:
        rationale_parts.append("Missing delivery evidence is noted, so the draft requests the relevant document.")
    if is_overdue:
        rationale_parts.append("The due date has passed with an outstanding balance, so the draft asks for an expected payment timeline.")
    if amount_received > MONEY_TOLERANCE:
        rationale_parts.append("A partial payment is recorded, so the draft uses the remaining outstanding balance (not the full invoice amount).")
    if not rationale_parts:
        rationale_parts.append("No discrepancy is recorded; the draft is a factual payment-status follow-up.")
    rationale_parts.append("All figures are taken from stored case/reconciliation data.")

    return {
        "subject": subject,
        "body": "\n".join(lines),
        "rationale": " ".join(rationale_parts),
        "findings": findings,
    }
