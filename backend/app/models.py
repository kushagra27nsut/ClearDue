from __future__ import annotations

from datetime import date, datetime, timezone

from sqlalchemy import Date, DateTime, Float, ForeignKey, Integer, String, Text, JSON
from sqlalchemy.orm import Mapped, mapped_column, relationship

from .database import Base


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


class ReceivableCase(Base):
    __tablename__ = "receivable_cases"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)
    buyer_name: Mapped[str] = mapped_column(String(160), nullable=False)
    invoice_number: Mapped[str] = mapped_column(String(80), nullable=False, index=True)
    invoice_date: Mapped[date | None] = mapped_column(Date, nullable=True)
    due_date: Mapped[date] = mapped_column(Date, nullable=False, index=True)
    invoice_amount: Mapped[float] = mapped_column(Float, nullable=False)
    po_number: Mapped[str] = mapped_column(String(80), nullable=False)
    po_amount: Mapped[float] = mapped_column(Float, nullable=False)
    invoiced_quantity: Mapped[float] = mapped_column(Float, nullable=False, default=0)
    ordered_quantity: Mapped[float] = mapped_column(Float, nullable=False, default=0)
    delivered_quantity: Mapped[float | None] = mapped_column(Float, nullable=True)
    amount_received: Mapped[float] = mapped_column(Float, nullable=False, default=0)
    notes: Mapped[str | None] = mapped_column(Text, nullable=True)
    status: Mapped[str] = mapped_column(String(40), nullable=False, default="Needs review")
    priority: Mapped[str] = mapped_column(String(20), nullable=False, default="Normal")
    issues: Mapped[list] = mapped_column(JSON, nullable=False, default=list)
    outstanding_amount: Mapped[float] = mapped_column(Float, nullable=False, default=0)
    last_reconciled_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now, onupdate=utc_now, nullable=False)

    documents: Mapped[list["CaseDocument"]] = relationship(back_populates="case", cascade="all, delete-orphan")
    actions: Mapped[list["CaseAction"]] = relationship(back_populates="case", cascade="all, delete-orphan")


class CaseDocument(Base):
    __tablename__ = "case_documents"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    case_id: Mapped[int] = mapped_column(ForeignKey("receivable_cases.id", ondelete="CASCADE"), nullable=False)
    document_type: Mapped[str] = mapped_column(String(40), nullable=False)
    original_filename: Mapped[str] = mapped_column(String(255), nullable=False)
    stored_filename: Mapped[str] = mapped_column(String(255), nullable=False, unique=True)
    storage_backend: Mapped[str] = mapped_column(String(20), nullable=False, default="local")
    # For local storage this is the local filename; for supabase it is the object key in the bucket.
    storage_key: Mapped[str | None] = mapped_column(String(500), nullable=True)
    content_type: Mapped[str | None] = mapped_column(String(120), nullable=True)
    size_bytes: Mapped[int] = mapped_column(Integer, nullable=False)
    extraction_status: Mapped[str] = mapped_column(String(30), nullable=False, default="not_started")
    extraction_data: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    extraction_error: Mapped[str | None] = mapped_column(Text, nullable=True)
    extracted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    applied_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    uploaded_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now, nullable=False)

    case: Mapped[ReceivableCase] = relationship(back_populates="documents")


class CaseAction(Base):
    __tablename__ = "case_actions"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    case_id: Mapped[int] = mapped_column(ForeignKey("receivable_cases.id", ondelete="CASCADE"), nullable=False)
    action_type: Mapped[str] = mapped_column(String(60), nullable=False)
    description: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now, nullable=False)

    case: Mapped[ReceivableCase] = relationship(back_populates="actions")
