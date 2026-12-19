from __future__ import annotations

import logging
import os
import tempfile
import uuid
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import BinaryIO, Iterator

import httpx
import io

from ..validation import sanitize_filename

logger = logging.getLogger("cleardue.storage")


class StorageError(RuntimeError):
    pass


class StorageNotFoundError(StorageError):
    pass


@dataclass(frozen=True)
class StoredObject:
    backend: str
    key: str
    size_bytes: int


def storage_backend_name() -> str:
    value = (os.getenv("STORAGE_BACKEND") or "local").strip().lower()
    if value not in {"local", "supabase"}:
        raise StorageError("STORAGE_BACKEND must be 'local' or 'supabase'")
    return value


def _local_upload_dir() -> Path:
    raw = (os.getenv("UPLOAD_DIR") or "").strip()
    if raw:
        path = Path(raw)
        if not path.is_absolute():
            # Relative to project root (backend/..)
            path = Path(__file__).resolve().parents[3] / path
        return path
    return Path(__file__).resolve().parents[3] / "uploads"


class LocalStorage:
    backend_name = "local"

    def __init__(self, base_dir: Path | None = None):
        self.base_dir = (base_dir or _local_upload_dir()).resolve()
        self.base_dir.mkdir(parents=True, exist_ok=True)

    def _resolve(self, key: str) -> Path:
        safe = Path(key).name
        path = (self.base_dir / safe).resolve()
        if self.base_dir not in path.parents and path != self.base_dir:
            raise StorageError("Invalid storage key")
        return path

    def save(self, *, content: bytes, filename: str, case_id: int, content_type: str | None = None) -> StoredObject:
        safe_name = sanitize_filename(filename)
        suffix = Path(safe_name).suffix.lower()
        # filename is already server-generated (case-{id}-{uuid}{suffix}); keep it stable for local storage.
        key = Path(safe_name).name or f"case-{case_id}-{uuid.uuid4().hex}{suffix}"
        path = self._resolve(key)
        path.write_bytes(content)
        return StoredObject(backend=self.backend_name, key=key, size_bytes=len(content))

    def open_read(self, key: str) -> BinaryIO:
        path = self._resolve(key)
        if not path.is_file():
            raise StorageNotFoundError("Stored document file is missing")
        return path.open("rb")

    def get_bytes(self, key: str) -> bytes:
        with self.open_read(key) as f:
            return f.read()

    def delete(self, key: str) -> None:
        path = self._resolve(key)
        path.unlink(missing_ok=True)

    @contextmanager
    def local_path_for_processing(self, key: str, *, suffix: str = "") -> Iterator[Path]:
        # Local files are already on disk; no temp copy needed.
        yield self._resolve(key)


class SupabaseStorage:
    backend_name = "supabase"

    def __init__(self):
        self.base_url = (os.getenv("SUPABASE_URL") or "").strip().rstrip("/")
        self.service_role_key = (os.getenv("SUPABASE_SERVICE_ROLE_KEY") or "").strip()
        self.bucket = (os.getenv("SUPABASE_BUCKET") or "cleardue-documents").strip() or "cleardue-documents"
        missing = []
        if not self.base_url:
            missing.append("SUPABASE_URL")
        if not self.service_role_key:
            missing.append("SUPABASE_SERVICE_ROLE_KEY")
        if missing:
            raise StorageError("Supabase storage is not configured: " + ", ".join(missing))
        # Basic sanity: service role key must never be exposed to frontend; keep server-side only.

    def _headers(self, *, content_type: str | None = None) -> dict[str, str]:
        headers = {
            "Authorization": f"Bearer {self.service_role_key}",
            "apikey": self.service_role_key,
        }
        if content_type:
            headers["Content-Type"] = content_type
        return headers

    def _object_url(self, key: str) -> str:
        # key is server-generated and path-safe; do not URL-encode slashes away except segments.
        from urllib.parse import quote
        quoted = "/".join(quote(part, safe="") for part in key.split("/"))
        return f"{self.base_url}/storage/v1/object/{quote(self.bucket, safe='')}/{quoted}"

    def _request(self, method: str, url: str, **kwargs) -> httpx.Response:
        timeout = kwargs.pop("timeout", 30.0)
        try:
            with httpx.Client(timeout=timeout, follow_redirects=False) as client:
                response = client.request(method, url, **kwargs)
        except httpx.HTTPError as exc:
            logger.warning("supabase_storage_network_error method=%s", method)
            raise StorageError("Could not reach document storage.") from exc
        return response

    def save(self, *, content: bytes, filename: str, case_id: int, content_type: str | None = None) -> StoredObject:
        safe_name = sanitize_filename(filename)
        suffix = Path(safe_name).suffix.lower()
        key = f"cases/{case_id}/{uuid.uuid4().hex}{suffix}"
        url = self._object_url(key)
        headers = self._headers(content_type=content_type or "application/octet-stream")
        headers["x-upsert"] = "false"
        response = self._request("POST", url, headers=headers, content=content)
        if response.status_code not in {200, 201}:
            logger.warning("supabase_storage_upload_failed status=%s", response.status_code)
            raise StorageError("Document upload to storage failed.")
        return StoredObject(backend=self.backend_name, key=key, size_bytes=len(content))

    def open_read(self, key: str):
        # For FastAPI streaming use get_bytes/iter in main; keep simple here.
        data = self.get_bytes(key)
        return io.BytesIO(data)

    def get_bytes(self, key: str) -> bytes:
        url = self._object_url(key)
        response = self._request("GET", url, headers=self._headers())
        if response.status_code == 404:
            raise StorageNotFoundError("Stored document file is missing")
        if response.status_code != 200:
            logger.warning("supabase_storage_download_failed status=%s", response.status_code)
            raise StorageError("Document download from storage failed.")
        return response.content

    def delete(self, key: str) -> None:
        # Supabase storage delete expects JSON array of paths.
        from urllib.parse import quote
        url = f"{self.base_url}/storage/v1/object/{quote(self.bucket, safe='')}"
        response = self._request("DELETE", url, headers=self._headers(content_type="application/json"), json={"prefixes": [key]})
        if response.status_code in {200, 204}:
            return
        # Some deployments use remove endpoint with different body; try fallback.
        if response.status_code in {400, 404}:
            # Attempt single-object delete endpoint.
            single = self._request("DELETE", self._object_url(key), headers=self._headers())
            if single.status_code in {200, 204, 404}:
                return
        logger.warning("supabase_storage_delete_failed status=%s", response.status_code)
        raise StorageError("Document deletion from storage failed.")

    @contextmanager
    def local_path_for_processing(self, key: str, *, suffix: str = "") -> Iterator[Path]:
        data = self.get_bytes(key)
        fd, name = tempfile.mkstemp(prefix="cleardue-doc-", suffix=suffix)
        path = Path(name)
        try:
            with os.fdopen(fd, "wb") as f:
                f.write(data)
            yield path
        finally:
            try:
                path.unlink(missing_ok=True)
            except Exception:
                logger.warning("temp_file_cleanup_failed")



def get_storage_for_backend(backend: str | None = None) -> LocalStorage | SupabaseStorage:
    name = (backend or storage_backend_name()).strip().lower()
    if name == "supabase":
        return SupabaseStorage()
    if name == "local":
        return LocalStorage()
    raise StorageError(f"Unsupported storage backend: {name}")


def get_storage() -> LocalStorage | SupabaseStorage:
    return get_storage_for_backend(storage_backend_name())
