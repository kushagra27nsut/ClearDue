from __future__ import annotations

import os
from pathlib import Path
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from sqlalchemy import create_engine, event, inspect, text
from sqlalchemy.orm import DeclarativeBase, sessionmaker


class Base(DeclarativeBase):
    pass


PROJECT_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_DB_PATH = PROJECT_ROOT / "cleardue.db"
DEFAULT_DATABASE_URL = f"sqlite:///{DEFAULT_DB_PATH.as_posix()}"


def is_sqlite_url(url: str) -> bool:
    return (url or "").startswith("sqlite")


def is_postgres_url(url: str) -> bool:
    url = (url or "").lower()
    return url.startswith("postgres://") or url.startswith("postgresql://") or url.startswith("postgresql+")


def is_sqlite_memory_url(url: str) -> bool:
    return url in {"sqlite://", "sqlite:///:memory:"} or (url or "").startswith("sqlite:///:memory:")


def normalize_database_url(url: str | None) -> str:
    """Normalize DATABASE_URL for SQLAlchemy while preserving local SQLite defaults.

    - sqlite URLs are returned unchanged.
    - postgres/postgresql URLs are normalized to the psycopg v3 SQLAlchemy driver.
    - remote PostgreSQL URLs default to sslmode=require when no sslmode is provided.
    """
    raw = (url or "").strip() or DEFAULT_DATABASE_URL
    if is_sqlite_url(raw):
        return raw

    lowered = raw.lower()
    if lowered.startswith("postgres://"):
        raw = "postgresql://" + raw[len("postgres://"):]
        lowered = raw.lower()
    if lowered.startswith("postgresql://"):
        raw = "postgresql+psycopg://" + raw[len("postgresql://"):]
    elif lowered.startswith("postgresql+psycopg2://"):
        # Prefer psycopg v3 for this deployment.
        raw = "postgresql+psycopg://" + raw[len("postgresql+psycopg2://"):]

    if is_postgres_url(raw):
        parts = urlsplit(raw)
        query = dict(parse_qsl(parts.query, keep_blank_values=True))
        host = (parts.hostname or "").lower()
        is_local = host in {"", "localhost", "127.0.0.1", "::1"}
        if not is_local and "sslmode" not in {k.lower() for k in query}:
            query["sslmode"] = "require"
        raw = urlunsplit((parts.scheme, parts.netloc, parts.path, urlencode(query), parts.fragment))
    return raw


DATABASE_URL = normalize_database_url(os.getenv("DATABASE_URL"))


def _engine_kwargs(database_url: str) -> dict:
    kwargs: dict = {
        "pool_pre_ping": True,
        "future": True,
    }
    if is_sqlite_url(database_url):
        kwargs["connect_args"] = {"check_same_thread": False, "timeout": 5}
    elif is_postgres_url(database_url):
        # Small pool for one Render Free instance + Supabase session pooler.
        kwargs["pool_size"] = int(os.getenv("DB_POOL_SIZE", "3"))
        kwargs["max_overflow"] = int(os.getenv("DB_MAX_OVERFLOW", "0"))
        kwargs["pool_timeout"] = int(os.getenv("DB_POOL_TIMEOUT", "30"))
        kwargs["pool_recycle"] = int(os.getenv("DB_POOL_RECYCLE", "1800"))
        kwargs["connect_args"] = {"connect_timeout": int(os.getenv("DB_CONNECT_TIMEOUT", "10"))}
    return kwargs


engine = create_engine(DATABASE_URL, **_engine_kwargs(DATABASE_URL))
SessionLocal = sessionmaker(bind=engine, autoflush=False, autocommit=False, expire_on_commit=False)


def apply_sqlite_pragmas(dbapi_connection, database_url: str) -> None:
    cursor = dbapi_connection.cursor()
    try:
        # Busy timeout prevents immediate "database is locked" failures under contention.
        cursor.execute("PRAGMA busy_timeout=5000")
        cursor.execute("PRAGMA foreign_keys=ON")
        # WAL improves concurrent read/write behavior for file-backed SQLite.
        # Skip for in-memory databases where WAL is not meaningful.
        if not is_sqlite_memory_url(database_url):
            cursor.execute("PRAGMA journal_mode=WAL")
    finally:
        cursor.close()


def configure_sqlite_engine(sqlite_engine, database_url: str) -> None:
    if not is_sqlite_url(database_url):
        return

    @event.listens_for(sqlite_engine, "connect")
    def _set_sqlite_pragmas(dbapi_connection, _connection_record) -> None:
        apply_sqlite_pragmas(dbapi_connection, database_url)


configure_sqlite_engine(engine, DATABASE_URL)


def get_db():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


def ensure_schema_compatibility(db_engine=engine) -> None:
    """Add additive, backward-compatible columns for existing databases.

    - SQLite: legacy local prototype DBs may predate extraction/storage columns.
    - PostgreSQL: if an existing DB was created before storage columns were added,
      add nullable/defaulted columns only (no drops, no data rewrites beyond safe backfill).
    """
    dialect = db_engine.dialect.name
    inspector = inspect(db_engine)
    if "case_documents" not in inspector.get_table_names():
        return
    existing = {column["name"] for column in inspector.get_columns("case_documents")}

    def _add(column: str, sql: str) -> None:
        if column in existing:
            return
        with db_engine.begin() as connection:
            connection.exec_driver_sql(sql)
        existing.add(column)

    if dialect == "sqlite":
        migrations = {
            "extraction_status": "ALTER TABLE case_documents ADD COLUMN extraction_status VARCHAR(30) NOT NULL DEFAULT 'not_started'",
            "extraction_data": "ALTER TABLE case_documents ADD COLUMN extraction_data JSON",
            "extraction_error": "ALTER TABLE case_documents ADD COLUMN extraction_error TEXT",
            "extracted_at": "ALTER TABLE case_documents ADD COLUMN extracted_at DATETIME",
            "applied_at": "ALTER TABLE case_documents ADD COLUMN applied_at DATETIME",
            "storage_backend": "ALTER TABLE case_documents ADD COLUMN storage_backend VARCHAR(20) NOT NULL DEFAULT 'local'",
            "storage_key": "ALTER TABLE case_documents ADD COLUMN storage_key VARCHAR(500)",
        }
        for name, sql in migrations.items():
            _add(name, sql)
    elif dialect == "postgresql":
        migrations = {
            "storage_backend": "ALTER TABLE case_documents ADD COLUMN IF NOT EXISTS storage_backend VARCHAR(20) NOT NULL DEFAULT 'local'",
            "storage_key": "ALTER TABLE case_documents ADD COLUMN IF NOT EXISTS storage_key VARCHAR(500)",
        }
        for name, sql in migrations.items():
            _add(name, sql)

    # Safe backfill for legacy rows (both dialects) when columns exist.
    existing = {column["name"] for column in inspect(db_engine).get_columns("case_documents")}
    if "storage_key" in existing and "stored_filename" in existing:
        with db_engine.begin() as connection:
            connection.exec_driver_sql(
                "UPDATE case_documents SET storage_key = stored_filename WHERE storage_key IS NULL OR storage_key = ''"
            )
            if "storage_backend" in existing:
                connection.exec_driver_sql(
                    "UPDATE case_documents SET storage_backend = 'local' WHERE storage_backend IS NULL OR storage_backend = ''"
                )


# Backward-compatible name used by existing imports/tests.
def ensure_sqlite_schema_compatibility(db_engine=engine) -> None:
    ensure_schema_compatibility(db_engine)


def check_database_ready() -> bool:
    """Lightweight connectivity check for readiness probes."""
    try:
        with engine.connect() as connection:
            connection.execute(text("SELECT 1"))
        return True
    except Exception:
        return False
