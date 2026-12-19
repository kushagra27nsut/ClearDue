from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import re
import secrets
import threading
import time
from collections import defaultdict
from dataclasses import dataclass

from fastapi import Request
from fastapi.responses import JSONResponse, RedirectResponse
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.responses import Response


CSRF_COOKIE = "cleardue_csrf"
SESSION_COOKIE = "cleardue_session"
CSRF_HEADER = "x-csrf-token"
CSRF_METHODS = {"POST", "PUT", "PATCH", "DELETE"}

PUBLIC_PATHS = {
    "/",
    "/login",
    "/api/health",
    "/api/ready",
    "/api/auth/login",
    "/api/auth/logout",
    "/api/auth/session",
}
# Public, read-only demo endpoints only. Real operator/data APIs remain authenticated.
PUBLIC_PREFIXES = ("/static/", "/api/demo/")
DEMO_READ_ONLY_METHODS = {"GET", "HEAD"}

DEFAULT_SESSION_MAX_AGE = 8 * 60 * 60
HASH_PREFIX = "pbkdf2_sha256"
HASH_PATTERN = re.compile(
    r"^pbkdf2_sha256\$(\d+)\$([0-9a-fA-F]{16,64})\$([0-9a-fA-F]{32,128})$"
)
MIN_PRODUCTION_ITERATIONS = 100_000
MIN_PRODUCTION_SECRET_LENGTH = 32

GENERATED_HASH_ITERATIONS = 210_000


class AuthConfigurationError(RuntimeError):
    """Raised when required authentication configuration is missing or invalid."""


@dataclass(frozen=True)
class AuthConfig:
    username: str
    password_hash: str
    session_secret: str
    production: bool
    session_max_age: int


def is_production() -> bool:
    return os.getenv("APP_ENV", "development").strip().lower() in {"production", "prod"}


def session_max_age() -> int:
    raw = os.getenv("APP_SESSION_MAX_AGE", str(DEFAULT_SESSION_MAX_AGE)).strip()
    try:
        value = int(raw)
    except ValueError as exc:
        raise AuthConfigurationError("APP_SESSION_MAX_AGE must be an integer number of seconds") from exc
    if value <= 0:
        raise AuthConfigurationError("APP_SESSION_MAX_AGE must be greater than zero")
    return value


def load_auth_config() -> AuthConfig:
    """Read and validate auth settings from the environment. Never returns plaintext credentials."""
    username = os.getenv("APP_USERNAME", "").strip()
    password_hash = os.getenv("APP_PASSWORD_HASH", "").strip()
    session_secret = os.getenv("APP_SESSION_SECRET", "").strip()
    production = is_production()

    missing = [
        name
        for name, value in (
            ("APP_USERNAME", username),
            ("APP_PASSWORD_HASH", password_hash),
            ("APP_SESSION_SECRET", session_secret),
        )
        if not value
    ]
    if missing:
        raise AuthConfigurationError(
            "Missing required authentication configuration: "
            + ", ".join(missing)
            + ". See .env.example and README for setup instructions."
        )

    match = HASH_PATTERN.fullmatch(password_hash)
    if not match:
        raise AuthConfigurationError(
            "APP_PASSWORD_HASH must be a salted PBKDF2 hash in "
            "pbkdf2_sha256$iterations$salt$hash format. Generate it with "
            "python scripts/generate_auth_config.py from the backend folder."
        )
    iterations = int(match.group(1))
    if iterations < 1:
        raise AuthConfigurationError("APP_PASSWORD_HASH iteration count is invalid")
    if production and iterations < MIN_PRODUCTION_ITERATIONS:
        raise AuthConfigurationError(
            f"APP_PASSWORD_HASH uses {iterations} iterations; production requires at least "
            f"{MIN_PRODUCTION_ITERATIONS}."
        )
    if production and len(session_secret) < MIN_PRODUCTION_SECRET_LENGTH:
        raise AuthConfigurationError(
            f"APP_SESSION_SECRET must be at least {MIN_PRODUCTION_SECRET_LENGTH} characters in production."
        )
    if production and len(username) < 3:
        raise AuthConfigurationError("APP_USERNAME must be at least 3 characters in production")

    return AuthConfig(
        username=username,
        password_hash=password_hash,
        session_secret=session_secret,
        production=production,
        session_max_age=session_max_age(),
    )


def hash_password(password: str, *, iterations: int = GENERATED_HASH_ITERATIONS) -> str:
    """Create a random-salt PBKDF2-HMAC-SHA256 hash string for configuration generation."""
    if not isinstance(password, str) or not password:
        raise ValueError("A non-empty password is required")
    salt = secrets.token_bytes(16)
    derived = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, iterations)
    return f"{HASH_PREFIX}${iterations}${salt.hex()}${derived.hex()}"


def verify_password(password: str, encoded: str) -> bool:
    """Constant-time verification against a stored salted PBKDF2 hash."""
    match = HASH_PATTERN.fullmatch(encoded or "")
    if not match:
        return False
    iterations = int(match.group(1))
    try:
        salt = bytes.fromhex(match.group(2))
        expected = bytes.fromhex(match.group(3))
    except ValueError:
        return False
    actual = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, iterations)
    return hmac.compare_digest(actual, expected)


def credentials_match(username: str, password: str, config: AuthConfig) -> bool:
    """Always run the password hash check to reduce username-enumeration timing differences."""
    password_ok = verify_password(password, config.password_hash)
    username_ok = hmac.compare_digest(str(username or "").strip(), config.username)
    return password_ok and username_ok


def new_csrf_token() -> str:
    return secrets.token_urlsafe(32)


def ensure_csrf_cookie(request: Request, response: Response) -> str:
    """Attach a readable double-submit CSRF cookie if the browser does not have one yet."""
    existing = request.cookies.get(CSRF_COOKIE, "")
    if existing:
        return existing
    token = new_csrf_token()
    response.set_cookie(
        CSRF_COOKIE,
        token,
        httponly=False,  # must be readable by the frontend to send the header
        secure=is_production(),
        samesite="lax",
        max_age=session_max_age(),
        path="/",
    )
    return token


def csrf_is_valid(request: Request) -> bool:
    cookie = request.cookies.get(CSRF_COOKIE, "")
    header = request.headers.get(CSRF_HEADER, "")
    if not cookie or not header:
        return False
    return hmac.compare_digest(cookie, header)


class LoginThrottle:
    """Small in-memory per-client sliding-window throttle for failed sign-in attempts."""

    def __init__(self, max_failures: int = 5, window_seconds: int = 60) -> None:
        self.max_failures = max_failures
        self.window_seconds = window_seconds
        self._attempts: dict[str, list[float]] = defaultdict(list)
        self._lock = threading.Lock()

    def _prune(self, key: str, now: float) -> None:
        cutoff = now - self.window_seconds
        self._attempts[key] = [stamp for stamp in self._attempts[key] if stamp > cutoff]

    def retry_after(self, key: str) -> int:
        now = time.monotonic()
        with self._lock:
            self._prune(key, now)
            failures = self._attempts[key]
            if len(failures) < self.max_failures:
                return 0
            return max(1, int(self.window_seconds - (now - failures[0])) + 1)

    def record_failure(self, key: str) -> None:
        now = time.monotonic()
        with self._lock:
            self._prune(key, now)
            self._attempts[key].append(now)

    def reset(self, key: str) -> None:
        with self._lock:
            self._attempts.pop(key, None)


LOGIN_THROTTLE = LoginThrottle()


def _b64encode(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).decode("ascii").rstrip("=")


def _b64decode(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


class SecureSessionMiddleware(BaseHTTPMiddleware):
    """Minimal signed-cookie session built only on the Python standard library.

    The cookie contains just a small JSON state dict plus an HMAC-SHA256 signature.
    It is never used to store financial data or credentials.
    """

    def __init__(
        self,
        app,
        *,
        secret_key: str,
        max_age: int,
        https_only: bool = False,
        cookie_name: str = SESSION_COOKIE,
    ) -> None:
        super().__init__(app)
        self._key = secret_key.encode("utf-8")
        self._max_age = max_age
        self._https_only = https_only
        self._cookie_name = cookie_name

    def _sign(self, payload: str) -> str:
        return hmac.new(self._key, payload.encode("ascii"), hashlib.sha256).hexdigest()

    def _load(self, raw: str) -> dict:
        try:
            payload, signature = raw.split(".", 1)
            if not hmac.compare_digest(signature, self._sign(payload)):
                return {}
            data = json.loads(_b64decode(payload))
            if not isinstance(data, dict):
                return {}
            if float(data.get("__exp", 0)) <= time.time():
                return {}
            return {k: v for k, v in data.items() if k != "__exp"}
        except (ValueError, TypeError, KeyError, json.JSONDecodeError):
            return {}

    def _dump(self, session: dict) -> str:
        payload = _b64encode(
            json.dumps(session, separators=(",", ":"), sort_keys=True).encode("utf-8")
        )
        return f"{payload}.{self._sign(payload)}"

    async def dispatch(self, request: Request, call_next):
        raw = request.cookies.get(self._cookie_name, "")
        request.scope["session"] = self._load(raw) if raw else {}
        response = await call_next(request)
        session = request.scope.get("session") or {}
        if not session:
            if raw:
                response.delete_cookie(self._cookie_name, path="/")
        else:
            session["__exp"] = time.time() + self._max_age
            response.set_cookie(
                self._cookie_name,
                self._dump(session),
                httponly=True,
                secure=self._https_only,
                samesite="lax",
                max_age=self._max_age,
                path="/",
            )
        return response


def session_is_authenticated(request: Request) -> bool:
    """Check the signed session for an unexpired authenticated flag; clears stale sessions."""
    session = request.scope.get("session")
    if not session or not session.get("authenticated"):
        return False
    issued_at = session.get("issued_at", 0)
    try:
        issued_at = float(issued_at)
    except (TypeError, ValueError):
        issued_at = 0
    if issued_at <= 0 or time.time() - issued_at > session_max_age():
        session.clear()
        return False
    return True


class SecurityMiddleware(BaseHTTPMiddleware):
    """Enforce authentication on all non-public routes and CSRF on state-changing requests."""

    def __init__(self, app, config: AuthConfig) -> None:
        super().__init__(app)
        self.config = config
        self.throttle = LOGIN_THROTTLE

    async def dispatch(self, request: Request, call_next):
        path = request.url.path
        if path.startswith("/api/demo/") and request.method.upper() not in DEMO_READ_ONLY_METHODS:
            return JSONResponse(
                {"detail": "Method Not Allowed"},
                status_code=405,
                headers={"Allow": "GET, HEAD"},
            )
        public = path in PUBLIC_PATHS or path.startswith(PUBLIC_PREFIXES)

        if not public and not session_is_authenticated(request):
            if path.startswith("/api/"):
                return JSONResponse(
                    {"detail": "Not authenticated"},
                    status_code=401,
                    headers={"WWW-Authenticate": "Session"},
                )
            return RedirectResponse("/login", status_code=303)

        if request.method.upper() in CSRF_METHODS and not csrf_is_valid(request):
            return JSONResponse({"detail": "CSRF token missing or invalid"}, status_code=403)

        return await call_next(request)


def client_key(request: Request) -> str:
    return request.client.host if request.client and request.client.host else "unknown"
