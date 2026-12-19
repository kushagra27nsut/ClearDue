"""Generate ClearDue authentication environment values.

Run from the backend folder:
    python scripts/generate_auth_config.py

The password is prompted for (never passed as an argument) and is not printed.
Copy the printed lines into the project-root .env file. Do not share the output.
"""

from __future__ import annotations

import getpass
import secrets
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.auth import hash_password  # noqa: E402


def main() -> None:
    username = input("Operator username: ").strip()
    if len(username) < 3:
        raise SystemExit("Username must be at least 3 characters.")

    password = getpass.getpass("New password: ")
    confirmation = getpass.getpass("Repeat password: ")
    if not password:
        raise SystemExit("Password cannot be empty.")
    if password != confirmation:
        raise SystemExit("Passwords do not match. Nothing was generated.")

    print("\nAdd these lines to the project-root .env file (do not share them):")
    print(f"APP_USERNAME={username}")
    print(f"APP_PASSWORD_HASH={hash_password(password)}")
    print(f"APP_SESSION_SECRET={secrets.token_urlsafe(32)}")
    print("APP_ENV=development  # change to production only behind HTTPS")
    print("APP_SESSION_MAX_AGE=28800  # 8 hours")


if __name__ == "__main__":
    main()
