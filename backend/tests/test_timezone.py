from __future__ import annotations

from datetime import date
from types import SimpleNamespace
from zoneinfo import ZoneInfo

from app.services.prioritization import build_action_queue
from app.services.reconciliation import reconcile_case


def test_zoneinfo_asia_kolkata_is_available():
    # Regression for Windows environments missing IANA tzdata.
    assert ZoneInfo("Asia/Kolkata").key == "Asia/Kolkata"


def test_reconciliation_uses_asia_kolkata_today_when_not_injected(monkeypatch):
    class FixedDateTime:
        @classmethod
        def now(cls, tz=None):
            assert tz is not None
            key = getattr(tz, "key", str(tz))
            # Reconciliation uses Asia/Kolkata for business "today" and UTC for the reconciled_at timestamp.
            assert key in {"Asia/Kolkata", "UTC"}
            cls.last_tz = key
            return cls()

        def date(self):
            return date(2026, 12, 19)

    monkeypatch.setattr("app.services.reconciliation.datetime", FixedDateTime)
    case = SimpleNamespace(
        invoice_amount=1000.0,
        po_amount=1000.0,
        invoiced_quantity=1.0,
        ordered_quantity=1.0,
        amount_received=0.0,
        delivered_quantity=1.0,
        due_date=date(2026, 12, 18),
        status="Overdue",
        issues=[],
    )
    result = reconcile_case(case)
    assert result["is_overdue"] is True
    assert result["days_overdue"] == 1


def test_action_queue_uses_asia_kolkata_today_when_not_injected(monkeypatch):
    class FixedDateTime:
        @classmethod
        def now(cls, tz=None):
            assert tz is not None
            key = getattr(tz, "key", str(tz))
            # Reconciliation uses Asia/Kolkata for business "today" and UTC for the reconciled_at timestamp.
            assert key in {"Asia/Kolkata", "UTC"}
            cls.last_tz = key
            return cls()

        def date(self):
            return date(2026, 12, 19)

    monkeypatch.setattr("app.services.prioritization.datetime", FixedDateTime)
    case = SimpleNamespace(
        id=1,
        buyer_name="Acme Retail Pvt. Ltd.",
        invoice_number="INV-1042",
        po_number="PO-7781",
        due_date=date(2026, 12, 2),
        status="Needs review",
        outstanding_amount=200000.0,
        issues=[{"code": "AMOUNT_MISMATCH", "title": "Invoice and purchase order amounts differ"}],
    )
    item = build_action_queue([case])[0]
    assert item["days_overdue"] == 17
    assert item["priority_score"] == 62
    assert item["priority_category"] == "HIGH"