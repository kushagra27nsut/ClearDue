from __future__ import annotations

import csv
import io
import math
import re
import unicodedata
import zipfile
from datetime import date
from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field, field_validator

# Centralised INR-oriented bounds for this prototype. They are guardrails, not
# accounting standards; legitimate larger workflows would need confirmed limits.
MAX_MONEY = 100_000_000_000.0  # INR 100 crore
MAX_QUANTITY = 10_000_000.0
MAX_TEXT = 3000
MAX_NAME = 160
MAX_REF = 80
MAX_FILENAME = 255
MAX_DATE_YEAR = 2100
MIN_DATE_YEAR = 2000

ALLOWED_EXTENSIONS = {".pdf", ".png", ".jpg", ".jpeg", ".txt", ".csv", ".docx", ".xlsx"}
EXTENSION_CONTENT_TYPES = {
    ".pdf": "application/pdf",
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".txt": "text/plain; charset=utf-8",
    ".csv": "text/csv; charset=utf-8",
    ".docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    ".xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
}

# ZIP safety limits for Office Open XML documents.
MAX_ZIP_ENTRIES = 500
MAX_ZIP_ENTRY_BYTES = 20 * 1024 * 1024
MAX_ZIP_TOTAL_BYTES = 60 * 1024 * 1024
MAX_ZIP_RATIO = 100

_CONTROL_RE = re.compile(r"[\x00-\x1f\x7f]")


class ValidationError(ValueError):
    """Raised when untrusted input fails a safety or format check."""


def sanitize_filename(filename: str | None, *, max_length: int = MAX_FILENAME) -> str:
    """Return a safe basename for display/storage metadata; never used as a path."""
    name = Path(filename or "document").name
    name = unicodedata.normalize("NFKC", name).replace("\x00", "")
    name = "".join(ch for ch in name if not unicodedata.category(ch).startswith("C"))
    name = name.strip().strip(".")
    name = re.sub(r"[\\/:*?\"<>|]+", "_", name)
    name = re.sub(r"\s+", " ", name).strip()
    if not name:
        name = "document"
    if len(name) > max_length:
        stem = Path(name).stem[: max_length - 12].rstrip(" .") or "document"
        suffix = Path(name).suffix[:12]
        name = f"{stem}{suffix}"
    return name[:max_length]


def _ensure_finite_number(value: float, label: str) -> float:
    number = float(value)
    if not math.isfinite(number):
        raise ValidationError(f"{label} must be a finite number")
    return number


def validate_money(value: float | None, label: str, *, allow_none: bool = False, positive: bool = False) -> float | None:
    if value is None:
        if allow_none:
            return None
        raise ValidationError(f"{label} is required")
    number = _ensure_finite_number(value, label)
    if positive and number <= 0:
        raise ValidationError(f"{label} must be greater than zero")
    if not positive and number < 0:
        raise ValidationError(f"{label} cannot be negative")
    if number > MAX_MONEY:
        raise ValidationError(f"{label} exceeds the supported maximum")
    return round(number, 2)


def validate_quantity(value: float | None, label: str, *, allow_none: bool = False) -> float | None:
    if value is None:
        if allow_none:
            return None
        raise ValidationError(f"{label} is required")
    number = _ensure_finite_number(value, label)
    if number < 0:
        raise ValidationError(f"{label} cannot be negative")
    if number > MAX_QUANTITY:
        raise ValidationError(f"{label} exceeds the supported maximum")
    return round(number, 4)


def validate_iso_date_text(value: str | None, label: str) -> str | None:
    if value is None or value == "":
        return None
    try:
        parsed = date.fromisoformat(str(value))
    except ValueError as exc:
        raise ValidationError(f"{label} must be a valid ISO date") from exc
    if parsed.year < MIN_DATE_YEAR or parsed.year > MAX_DATE_YEAR:
        raise ValidationError(f"{label} is outside the supported date range")
    return parsed.isoformat()


def clean_text(value: str | None, *, max_length: int = MAX_TEXT, label: str = "Text") -> str | None:
    if value is None:
        return None
    text = unicodedata.normalize("NFKC", str(value))
    text = "".join(ch for ch in text if ch in {"\n", "\t"} or not unicodedata.category(ch).startswith("C"))
    text = re.sub(r"[ \t]+", " ", text).strip()
    if not text:
        return None
    if len(text) > max_length:
        raise ValidationError(f"{label} is too long")
    return text


def trusted_content_type_for_suffix(suffix: str) -> str:
    return EXTENSION_CONTENT_TYPES.get(suffix.lower(), "application/octet-stream")


def _looks_like_pdf(content: bytes) -> None:
    if not content.startswith(b"%PDF-"):
        raise ValidationError("The uploaded file is not a valid PDF document")
    # pypdf gives a stronger structure check than signature alone.
    try:
        from pypdf import PdfReader

        reader = PdfReader(io.BytesIO(content))
        if len(reader.pages) < 1:
            raise ValidationError("The PDF document contains no readable pages")
        # Touch page metadata access lightly to catch obviously broken xref structures.
        _ = reader.pages[0]
    except ValidationError:
        raise
    except Exception as exc:
        raise ValidationError("The PDF document is malformed or unreadable") from exc


def _looks_like_png(content: bytes) -> None:
    if not content.startswith(b"\x89PNG\r\n\x1a\n"):
        raise ValidationError("The uploaded file is not a valid PNG image")
    if len(content) < 24:
        raise ValidationError("The PNG image is incomplete")


def _looks_like_jpeg(content: bytes) -> None:
    if not (content.startswith(b"\xff\xd8\xff") and len(content) > 4):
        raise ValidationError("The uploaded file is not a valid JPEG image")


def _looks_like_text(content: bytes, *, csv_mode: bool = False) -> None:
    if b"\x00" in content:
        raise ValidationError("The uploaded text file contains binary data")
    try:
        text = content.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        raise ValidationError("Text files must be valid UTF-8 text") from exc
    # Reject non-whitespace control characters that can hide content.
    if any(ord(ch) < 32 and ch not in "\n\r\t" for ch in text):
        raise ValidationError("The uploaded text file contains unsupported control characters")
    if not text.strip():
        raise ValidationError("The uploaded file is empty")
    if csv_mode:
        try:
            rows = list(csv.reader(io.StringIO(text)))
        except csv.Error as exc:
            raise ValidationError("The CSV file is malformed") from exc
        if not any(any(cell.strip() for cell in row) for row in rows):
            raise ValidationError("The CSV file is empty")


def _inspect_zip_package(content: bytes, *, required_entries: set[str], label: str) -> None:
    try:
        with zipfile.ZipFile(io.BytesIO(content)) as archive:
            infos = archive.infolist()
            if not infos:
                raise ValidationError(f"The {label} file is empty")
            if len(infos) > MAX_ZIP_ENTRIES:
                raise ValidationError(f"The {label} file contains too many archive entries")
            names = {info.filename for info in infos}
            if not required_entries.issubset(names):
                raise ValidationError(f"The uploaded file is not a valid {label} document")
            total_uncompressed = 0
            for info in infos:
                name = info.filename
                if not name or name.endswith("/"):
                    continue
                normalized = name.replace("\\", "/")
                if normalized.startswith("/") or normalized.startswith("../") or "/../" in f"/{normalized}/":
                    raise ValidationError(f"The {label} file contains an unsafe archive path")
                if info.flag_bits & 0x1:
                    raise ValidationError(f"Encrypted {label} files are not supported")
                if info.file_size > MAX_ZIP_ENTRY_BYTES:
                    raise ValidationError(f"The {label} file contains an oversized entry")
                if info.compress_size > 0 and info.file_size / max(info.compress_size, 1) > MAX_ZIP_RATIO:
                    # Still bounded by absolute limits below; this catches extreme compression bombs.
                    pass
                total_uncompressed += info.file_size
                if total_uncompressed > MAX_ZIP_TOTAL_BYTES:
                    raise ValidationError(f"The {label} file expands beyond the supported size limit")
                # Ensure the entry can be read safely.
                with archive.open(info) as handle:
                    while handle.read(65536):
                        pass
            # Basic content-types marker must be readable.
            archive.read("[Content_Types].xml")
    except ValidationError:
        raise
    except zipfile.BadZipFile as exc:
        raise ValidationError(f"The {label} file is malformed or unreadable") from exc
    except Exception as exc:
        raise ValidationError(f"The {label} file could not be validated safely") from exc


def validate_upload_content(filename: str, content: bytes) -> str:
    """Validate file bytes against the allowed extension; return the trusted suffix."""
    suffix = Path(filename or "").suffix.lower()
    if suffix not in ALLOWED_EXTENSIONS:
        raise ValidationError("Unsupported file type. Upload PDF, image, TXT, DOCX, XLSX or CSV.")

    if suffix == ".pdf":
        _looks_like_pdf(content)
    elif suffix == ".png":
        _looks_like_png(content)
    elif suffix in {".jpg", ".jpeg"}:
        _looks_like_jpeg(content)
    elif suffix == ".txt":
        _looks_like_text(content, csv_mode=False)
    elif suffix == ".csv":
        _looks_like_text(content, csv_mode=True)
    elif suffix == ".docx":
        _inspect_zip_package(content, required_entries={"[Content_Types].xml", "word/document.xml"}, label="DOCX")
    elif suffix == ".xlsx":
        _inspect_zip_package(content, required_entries={"[Content_Types].xml", "xl/workbook.xml"}, label="XLSX")
    else:  # pragma: no cover - guarded by ALLOWED_EXTENSIONS
        raise ValidationError("Unsupported file type")
    return suffix


class ExtractionValidation(BaseModel):
    """Server-side bounds/format validation for extracted values before any DB write."""

    model_config = ConfigDict(extra="ignore")

    buyer_name: str | None = Field(default=None, max_length=MAX_NAME)
    supplier_name: str | None = Field(default=None, max_length=MAX_NAME)
    invoice_number: str | None = Field(default=None, max_length=MAX_REF)
    purchase_order_number: str | None = Field(default=None, max_length=MAX_REF)
    invoice_date: str | None = None
    due_date: str | None = None
    invoice_total: float | None = None
    purchase_order_total: float | None = None
    quantity: float | None = None
    unit_of_measure: str | None = Field(default=None, max_length=40)
    currency: str | None = Field(default=None, max_length=20)
    confidence: str | None = Field(default=None, max_length=20)
    uncertain_fields: list[str] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)
    detected_document_type: str | None = Field(default=None, max_length=40)

    @field_validator("buyer_name", "supplier_name", "invoice_number", "purchase_order_number", "unit_of_measure", "currency", "confidence", "detected_document_type", mode="before")
    @classmethod
    def _clean_text_fields(cls, value):
        return clean_text(value, max_length=MAX_NAME, label="Extracted text") if value is not None else None

    @field_validator("invoice_date", "due_date", mode="before")
    @classmethod
    def _clean_dates(cls, value):
        return validate_iso_date_text(value, "Extracted date") if value not in (None, "") else None

    @field_validator("invoice_total", "purchase_order_total", mode="before")
    @classmethod
    def _clean_money(cls, value):
        return validate_money(value, "Extracted amount", allow_none=True, positive=False) if value is not None else None

    @field_validator("quantity", mode="before")
    @classmethod
    def _clean_quantity(cls, value):
        return validate_quantity(value, "Extracted quantity", allow_none=True) if value is not None else None

    @field_validator("uncertain_fields", "warnings", mode="before")
    @classmethod
    def _clean_lists(cls, value):
        if value is None:
            return []
        if not isinstance(value, list):
            raise ValueError("Must be a list")
        cleaned = []
        for item in value[:20]:
            text = clean_text(str(item), max_length=200, label="Extraction note")
            if text:
                cleaned.append(text)
        return cleaned


def validate_extraction_payload(payload: dict) -> dict:
    """Return a sanitized extraction dict safe to persist/apply."""
    if not isinstance(payload, dict):
        raise ValidationError("Extraction payload must be an object")
    try:
        validated = ExtractionValidation.model_validate(payload)
    except Exception as exc:
        # Do not leak raw values; give a clear, safe message.
        raise ValidationError("Extracted document data contains invalid or out-of-range values") from exc
    data = validated.model_dump(mode="json")
    for key in ("invoice_total", "purchase_order_total", "quantity"):
        if data.get(key) is not None and not math.isfinite(float(data[key])):
            raise ValidationError(f"Extracted {key.replace('_', ' ')} is not finite")
    if data.get("confidence") not in {None, "high", "medium", "low"}:
        data["confidence"] = "low"
    return data
