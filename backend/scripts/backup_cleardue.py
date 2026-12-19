"""Create a consistent local backup of the ClearDue SQLite database and uploads.

Run from the backend folder:
    python scripts/backup_cleardue.py

Optional:
    python scripts/backup_cleardue.py --output-dir ../backups

This script never prints secrets and never modifies the live database or uploads.
"""

from __future__ import annotations

import argparse
import os
import json
import shutil
import sqlite3
import sys
from datetime import datetime, timezone
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_DB = PROJECT_ROOT / "cleardue.db"
DEFAULT_UPLOADS = PROJECT_ROOT / "uploads"
DEFAULT_OUTPUT = PROJECT_ROOT / "backups"


def backup_sqlite_db(source: Path, destination: Path) -> None:
    if not source.exists():
        raise FileNotFoundError(f"Database not found: {source}")
    destination.parent.mkdir(parents=True, exist_ok=True)
    src = sqlite3.connect(f"file:{source.as_posix()}?mode=ro", uri=True, timeout=5)
    try:
        src.execute("PRAGMA busy_timeout=5000")
        dst = sqlite3.connect(destination)
        try:
            src.backup(dst)
            dst.execute("PRAGMA integrity_check").fetchone()
        finally:
            dst.close()
    finally:
        src.close()


def copy_uploads(source: Path, destination: Path) -> int:
    destination.mkdir(parents=True, exist_ok=True)
    count = 0
    if not source.exists():
        return 0
    for item in source.rglob("*"):
        if item.is_file():
            relative = item.relative_to(source)
            target = destination / relative
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(item, target)
            count += 1
    return count


def verify_backup(db_path: Path) -> None:
    conn = sqlite3.connect(f"file:{db_path.as_posix()}?mode=ro", uri=True, timeout=5)
    try:
        row = conn.execute("PRAGMA integrity_check").fetchone()
        if not row or row[0] != "ok":
            raise RuntimeError("SQLite integrity_check did not return ok")
        conn.execute("SELECT name FROM sqlite_master LIMIT 1").fetchone()
    finally:
        conn.close()


def main() -> int:
    parser = argparse.ArgumentParser(description="Back up ClearDue local SQLite database and uploads.")
    parser.add_argument("--db", default=str(DEFAULT_DB), help="Path to cleardue.db")
    parser.add_argument("--uploads", default=str(DEFAULT_UPLOADS), help="Path to uploads directory")
    parser.add_argument("--output-dir", default=str(DEFAULT_OUTPUT), help="Backup output directory")
    args = parser.parse_args()

    db_url = os.getenv("DATABASE_URL", "").strip()
    if db_url and not db_url.lower().startswith("sqlite"):
        print(
            "This script supports local SQLite backups only. "
            "For Supabase/PostgreSQL use a PostgreSQL export (pg_dump) from a trusted environment, "
            "and export Supabase Storage objects separately. See README for manual backup guidance.",
            file=sys.stderr,
        )
        return 2

    db_path = Path(args.db).resolve()
    uploads_path = Path(args.uploads).resolve()
    output_dir = Path(args.output_dir).resolve()
    timestamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    backup_root = output_dir / f"cleardue-backup-{timestamp}"
    backup_db = backup_root / "cleardue.db"
    backup_uploads = backup_root / "uploads"
    manifest_path = backup_root / "manifest.json"

    backup_sqlite_db(db_path, backup_db)
    files_copied = copy_uploads(uploads_path, backup_uploads)
    verify_backup(backup_db)

    manifest = {
        "created_at_utc": timestamp,
        "database_backup": backup_db.name,
        "uploads_backup": "uploads",
        "uploads_files_copied": files_copied,
        "notes": [
            "This backup contains local application data. Store it securely.",
            "Do not copy .env secrets into backup artifacts.",
        ],
    }
    manifest_path.write_text(json.dumps(manifest, indent=2), encoding="utf-8")

    print(f"Backup created: {backup_root}")
    print(f"Database: {backup_db}")
    print(f"Uploads files copied: {files_copied}")
    print(f"Manifest: {manifest_path}")
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except Exception as exc:
        print(f"Backup failed: {exc}", file=sys.stderr)
        raise SystemExit(1)
