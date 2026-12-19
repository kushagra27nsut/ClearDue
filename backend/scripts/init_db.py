"""Safely initialize ClearDue database tables for an empty database.

Use this for a fresh PostgreSQL/Supabase deployment before first start if desired.
It is safe to run multiple times.

What it does:
- creates missing tables/indexes from existing SQLAlchemy models
- applies the existing SQLite compatibility step for SQLite databases

What it NEVER does:
- drops tables
- deletes or overwrites existing rows
- seeds demo/business data

Run from backend folder:
  python scripts/init_db.py
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app.database import Base, engine, ensure_sqlite_schema_compatibility  # noqa: E402
import app.models  # noqa: F401,E402  # register models


def main() -> int:
    # Print only safe connection metadata.
    dialect = engine.dialect.name
    print(f"Initializing ClearDue database (dialect={dialect})...")
    Base.metadata.create_all(bind=engine)
    ensure_sqlite_schema_compatibility(engine)
    print("Database initialization complete. No data was dropped, overwritten, or seeded.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
