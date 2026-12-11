"""Direct browser-to-Vercel-Blob uploads for large PDFs.

Vercel Functions reject request bodies above 4.5 MB, so PDFs up to 50 MB are
uploaded by the browser straight to a *private* Vercel Blob store. The backend
only signs a short-lived client token (same format as
``@vercel/blob``'s ``generateClientTokenFromReadWriteToken``), then downloads
the blob into a temporary file, validates it, and deletes the blob.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import re
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

UPLOAD_PREFIX = "naskira-uploads"
CLIENT_TOKEN_EVENT = "blob.generate-client-token"
_CHAT_ID_PATTERN = re.compile(r"^[A-Za-z0-9_-]{1,80}$")


class BlobUploadError(ValueError):
    """Raised for user-facing problems with a Blob upload."""

    def __init__(self, message: str, status_code: int = 400):
        super().__init__(message)
        self.status_code = status_code


def store_id_from_token(read_write_token: str) -> str:
    # Format: vercel_blob_rw_<storeId>_<secret>
    parts = (read_write_token or "").split("_")
    return parts[3] if len(parts) > 3 else ""


def chat_prefix(chat_id: str) -> str:
    if not _CHAT_ID_PATTERN.match(chat_id or ""):
        raise BlobUploadError("ID percakapan tidak valid.")
    return f"{UPLOAD_PREFIX}/{chat_id}/"


def generate_client_token(
    read_write_token: str,
    *,
    pathname: str,
    maximum_size_in_bytes: int,
    allowed_content_types: list[str],
    valid_seconds: int = 600,
    add_random_suffix: bool = True,
    now_ms: int | None = None,
) -> str:
    store_id = store_id_from_token(read_write_token)
    if not store_id:
        raise BlobUploadError(
            "BLOB_READ_WRITE_TOKEN tidak valid pada backend.", status_code=500
        )
    issued = int(time.time() * 1000) if now_ms is None else now_ms
    payload_json = json.dumps(
        {
            "allowedContentTypes": allowed_content_types,
            "maximumSizeInBytes": maximum_size_in_bytes,
            "addRandomSuffix": add_random_suffix,
            "pathname": pathname,
            "validUntil": issued + valid_seconds * 1000,
        },
        separators=(",", ":"),
        ensure_ascii=False,
    )
    payload = base64.b64encode(payload_json.encode("utf-8")).decode("ascii")
    secured_key = hmac.new(
        read_write_token.encode("utf-8"), payload.encode("ascii"), hashlib.sha256
    ).hexdigest()
    encoded = base64.b64encode(f"{secured_key}.{payload}".encode("ascii")).decode("ascii")
    return f"vercel_blob_client_{store_id}_{encoded}"


def validate_token_request(body: dict) -> tuple[str, str]:
    """Return (chat_id, pathname) from a ``@vercel/blob/client`` token request."""
    if not isinstance(body, dict) or body.get("type") != CLIENT_TOKEN_EVENT:
        raise BlobUploadError("Jenis permintaan upload tidak dikenali.")
    payload = body.get("payload") or {}
    pathname = str(payload.get("pathname") or "")
    client_payload = payload.get("clientPayload") or ""
    try:
        chat_id = str(json.loads(client_payload).get("chatId") or "")
    except (TypeError, ValueError, AttributeError):
        chat_id = ""
    prefix = chat_prefix(chat_id)
    name = pathname[len(prefix):] if pathname.startswith(prefix) else ""
    if not name or "/" in name or ".." in name or not name.lower().endswith(".pdf"):
        raise BlobUploadError("Lokasi upload PDF tidak valid.")
    return chat_id, pathname


def normalize_blob_pathname(chat_id: str, reference: str) -> str:
    """Accept a blob pathname or delivery URL that belongs to this chat only."""
    value = (reference or "").strip()
    if value.startswith("https://"):
        match = re.match(
            r"^https://[a-z0-9]+\.(?:private|public)\.blob\.vercel-storage\.com/([^?#]+)",
            value,
        )
        if not match:
            raise BlobUploadError("Referensi file upload tidak valid.")
        value = match.group(1)
    prefix = chat_prefix(chat_id)
    name = value[len(prefix):] if value.startswith(prefix) else ""
    if not name or "/" in name or ".." in name or not name.lower().endswith(".pdf"):
        raise BlobUploadError("Referensi file upload bukan PDF milik percakapan ini.")
    return value


class BlobStorage:
    """Thin wrapper over the official ``vercel.blob`` sync SDK."""

    def __init__(self, access: str = "private"):
        self.access = access

    @staticmethod
    def _sdk():
        from vercel.blob import sync as blob_sdk  # imported lazily

        return blob_sdk

    def download(self, pathname: str, destination: Path, max_bytes: int) -> tuple[int, str]:
        blob_sdk = self._sdk()
        try:
            metadata = blob_sdk.head_blob(pathname)
        except blob_sdk.BlobNotFoundError as exc:
            raise BlobUploadError(
                "File upload tidak ditemukan atau sudah kedaluwarsa. Unggah ulang PDF.",
                status_code=404,
            ) from exc
        except blob_sdk.BlobError as exc:
            raise BlobUploadError(
                f"Penyimpanan upload tidak dapat diakses: {exc.__class__.__name__}.",
                status_code=502,
            ) from exc
        if metadata.size > max_bytes:
            raise BlobUploadError(
                f"Ukuran file melebihi batas {max_bytes // (1024 * 1024)} MB.",
                status_code=413,
            )
        destination.parent.mkdir(parents=True, exist_ok=True)
        digest = hashlib.sha256()
        total = 0
        try:
            with blob_sdk.stream_blob(pathname, access=self.access) as download, destination.open(
                "wb"
            ) as target:
                for chunk in download:
                    total += len(chunk)
                    if total > max_bytes:
                        raise BlobUploadError(
                            f"Ukuran file melebihi batas {max_bytes // (1024 * 1024)} MB.",
                            status_code=413,
                        )
                    digest.update(chunk)
                    target.write(chunk)
        except BlobUploadError:
            destination.unlink(missing_ok=True)
            raise
        except blob_sdk.BlobError as exc:
            destination.unlink(missing_ok=True)
            raise BlobUploadError(
                f"Gagal mengambil file upload: {exc.__class__.__name__}.", status_code=502
            ) from exc
        return total, digest.hexdigest()

    def delete(self, pathname: str) -> None:
        try:
            self._sdk().delete_blob(pathname)
        except Exception:
            # Best effort: the stale sweep removes leftovers later.
            pass

    def delete_stale(self, older_than_minutes: int = 60, limit: int = 200) -> int:
        """Best-effort removal of abandoned uploads (never sent for analysis)."""
        blob_sdk = self._sdk()
        cutoff = datetime.now(timezone.utc) - timedelta(minutes=older_than_minutes)
        stale: list[str] = []
        try:
            for item in blob_sdk.query_blobs(prefix=f"{UPLOAD_PREFIX}/", page_size=200):
                uploaded_at = item.uploaded_at
                if uploaded_at.tzinfo is None:
                    uploaded_at = uploaded_at.replace(tzinfo=timezone.utc)
                if uploaded_at < cutoff:
                    stale.append(item.pathname)
                if len(stale) >= limit:
                    break
            if stale:
                blob_sdk.delete_blob(stale)
        except Exception:
            return 0
        return len(stale)
