from __future__ import annotations

import math
from datetime import date, datetime

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from .validation import MAX_MONEY, MAX_NAME, MAX_QUANTITY, MAX_REF, MAX_TEXT, clean_text


class CaseCreate(BaseModel):
    buyer_name: str = Field(min_length=2, max_length=MAX_NAME)
    invoice_number: str = Field(min_length=1, max_length=MAX_REF)
    invoice_date: date | None = None
    due_date: date
    invoice_amount: float = Field(gt=0, le=MAX_MONEY)
    po_number: str = Field(min_length=1, max_length=MAX_REF)
    po_amount: float = Field(gt=0, le=MAX_MONEY)
    invoiced_quantity: float = Field(ge=0, le=MAX_QUANTITY)
    ordered_quantity: float = Field(ge=0, le=MAX_QUANTITY)
    delivered_quantity: float | None = Field(default=None, ge=0, le=MAX_QUANTITY)
    amount_received: float = Field(default=0, ge=0, le=MAX_MONEY)
    notes: str | None = Field(default=None, max_length=MAX_TEXT)

    @field_validator("buyer_name", "invoice_number", "po_number")
    @classmethod
    def trim_strings(cls, value: str) -> str:
        cleaned = clean_text(value, max_length=MAX_NAME, label="Field")
        if not cleaned:
            raise ValueError("This field cannot be blank")
        return cleaned

    @field_validator("notes")
    @classmethod
    def clean_notes(cls, value: str | None) -> str | None:
        return clean_text(value, max_length=MAX_TEXT, label="Notes") if value is not None else None

    @field_validator(
        "invoice_amount",
        "po_amount",
        "invoiced_quantity",
        "ordered_quantity",
        "delivered_quantity",
        "amount_received",
        mode="before",
    )
    @classmethod
    def reject_non_finite_numbers(cls, value):
        if value is None or isinstance(value, bool):
            return value
        if isinstance(value, (int, float)) and not math.isfinite(float(value)):
            raise ValueError("Value must be a finite number")
        return value

    @field_validator("invoice_date", "due_date")
    @classmethod
    def validate_date_range(cls, value: date | None) -> date | None:
        if value is None:
            return value
        if value.year < 2000 or value.year > 2100:
            raise ValueError("Date is outside the supported range")
        return value

    @model_validator(mode="after")
    def validate_business_rules(self):
        if self.amount_received > self.invoice_amount:
            raise ValueError("Amount received cannot exceed invoice amount")
        return self


class DocumentOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: int
    document_type: str
    original_filename: str
    content_type: str | None
    size_bytes: int
    extraction_status: str
    extraction_data: dict | None
    extraction_error: str | None
    extracted_at: datetime | None
    applied_at: datetime | None
    uploaded_at: datetime


class ActionOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: int
    action_type: str
    description: str
    created_at: datetime


class CaseOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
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
    outstanding_amount: float
    notes: str | None
    status: str
    priority: str
    issues: list[dict]
    last_reconciled_at: datetime | None
    created_at: datetime
    updated_at: datetime
    documents: list[DocumentOut] = []
    actions: list[ActionOut] = []


class DraftOut(BaseModel):
    subject: str
    body: str
    rationale: str
    findings: list[str] = []


class ScoreComponentOut(BaseModel):
    points: int
    max_points: int
    reason: str
    days_overdue: int | None = None
    outstanding_amount: float | None = None


class ScoreBreakdownOut(BaseModel):
    overdue: ScoreComponentOut
    outstanding_exposure: ScoreComponentOut
    amount_mismatch: ScoreComponentOut
    quantity_discrepancy: ScoreComponentOut
    missing_evidence: ScoreComponentOut


class ActionQueueItemOut(BaseModel):
    case_id: int
    buyer_name: str
    invoice_number: str
    po_number: str
    due_date: date
    status: str
    outstanding_amount: float
    days_overdue: int
    priority_score: int
    max_score: int
    priority_category: str
    score_breakdown: ScoreBreakdownOut
    reason: str
    recommended_actions: list[str]
