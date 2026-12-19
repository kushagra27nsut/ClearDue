"""Deterministic test authentication configuration.

These are test-only values. The real .env file is never read or modified here.
This module is imported by pytest before any test module, so app.main sees them.
"""

from __future__ import annotations

import hashlib
import os

_SALT = "0123456789abcdef0123456789abcdef"
_PASSWORD = "test-password"
_DERIVED = hashlib.pbkdf2_hmac("sha256", _PASSWORD.encode("utf-8"), bytes.fromhex(_SALT), 2000).hex()

os.environ["APP_ENV"] = "test"
os.environ["APP_USERNAME"] = "testoperator"
os.environ["APP_PASSWORD_HASH"] = f"pbkdf2_sha256$2000${_SALT}${_DERIVED}"
os.environ["APP_SESSION_SECRET"] = "test-only-session-secret-not-for-production"
os.environ["APP_SESSION_MAX_AGE"] = "28800"
