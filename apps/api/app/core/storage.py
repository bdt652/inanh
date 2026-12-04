from __future__ import annotations

import json
import logging
from io import BytesIO
from pathlib import Path
import shutil
from typing import BinaryIO
from urllib.parse import urlparse

try:
    from minio import Minio
    from minio.error import S3Error
except Exception:  # pragma: no cover - optional dependency in local test environments
    Minio = None  # type: ignore[assignment]

    class S3Error(Exception):
        code = "UnknownError"

from app.core.config import settings
from app.core.uploads import ensure_uploads_dir

logger = logging.getLogger(__name__)


class StorageUnavailableError(RuntimeError):
    pass


def _storage_backend() -> str:
    return settings.storage_backend.strip().lower()


def _is_local_backend() -> bool:
    return _storage_backend() == "local"


def _storage_bucket_name() -> str:
    return settings.r2_bucket_name if _storage_backend() == "r2" else settings.minio_bucket_name


def _parse_minio_endpoint() -> tuple[str, bool]:
    raw_endpoint = settings.minio_endpoint.strip()
    parsed = urlparse(raw_endpoint)
    if parsed.scheme in {"http", "https"} and parsed.netloc:
        return parsed.netloc, parsed.scheme == "https"
    if raw_endpoint.startswith("http://"):
        return raw_endpoint.replace("http://", "", 1), False
    if raw_endpoint.startswith("https://"):
        return raw_endpoint.replace("https://", "", 1), True
    return raw_endpoint, settings.minio_secure


def _build_minio_client() -> Minio:
    """Build the selected S3 client; retain the name for existing callers/mocks."""
    if Minio is None:
        raise StorageUnavailableError("MinIO client dependency is not installed.")
    if _storage_backend() == "r2":
        if not all(value.strip() for value in (
            settings.r2_endpoint, settings.r2_bucket_name,
            settings.r2_access_key_id, settings.r2_secret_access_key,
        )):
            raise StorageUnavailableError("R2 endpoint, bucket, and credentials must be configured.")
        parsed = urlparse(settings.r2_endpoint.strip())
        if (parsed.scheme != "https" or not parsed.hostname or parsed.username or parsed.password
                or parsed.path not in {"", "/"} or parsed.query or parsed.fragment):
            raise StorageUnavailableError("R2 endpoint must be an HTTPS origin without a bucket path.")
        return Minio(
            parsed.netloc,
            access_key=settings.r2_access_key_id,
            secret_key=settings.r2_secret_access_key,
            secure=True,
            region="auto",
        )
    endpoint, secure = _parse_minio_endpoint()
    return Minio(
        endpoint,
        access_key=settings.minio_root_user,
        secret_key=settings.minio_root_password,
        secure=secure,
    )


def _resolve_local_path(object_path: str) -> Path:
    parts = [segment for segment in Path(object_path).parts if segment not in {"", ".", "..", "/", "\\"}]
    target_path = (ensure_uploads_dir() / Path(*parts)).resolve()
    uploads_root = ensure_uploads_dir().resolve()
    if uploads_root not in target_path.parents and target_path != uploads_root:
        raise FileNotFoundError(object_path)
    return target_path


def ensure_storage_ready() -> None:
    if _is_local_backend():
        ensure_uploads_dir()
        return
    try:
        client = _build_minio_client()
        if _storage_backend() == "r2":
            if not client.bucket_exists(_storage_bucket_name()):
                raise StorageUnavailableError("Configured R2 bucket does not exist or is inaccessible.")
            return
        if not client.bucket_exists(settings.minio_bucket_name):
            client.make_bucket(settings.minio_bucket_name)
        _ensure_public_read_policy(client)
    except StorageUnavailableError:
        raise
    except Exception as exc:
        raise StorageUnavailableError("Failed to initialize MinIO storage.") from exc


def _public_read_policy(bucket_name: str) -> str:
    """Read-only bucket policy so direct media URLs are publicly viewable."""
    return json.dumps(
        {
            "Version": "2012-10-17",
            "Statement": [
                {
                    "Effect": "Allow",
                    "Principal": {"AWS": ["*"]},
                    "Action": ["s3:GetObject"],
                    "Resource": [f"arn:aws:s3:::{bucket_name}/*"],
                }
            ],
        }
    )


def _ensure_public_read_policy(client) -> None:
    """Best-effort: allow public GET on objects so <img> URLs don't 403."""
    try:
        client.set_bucket_policy(settings.minio_bucket_name, _public_read_policy(settings.minio_bucket_name))
    except Exception as exc:
        logger.warning("Could not set public read policy on bucket %s: %s", settings.minio_bucket_name, exc)


def store_object_bytes(object_path: str, data: bytes, content_type: str) -> None:
    if _is_local_backend():
        destination = _resolve_local_path(object_path)
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_bytes(data)
        return
    try:
        client = _build_minio_client()
        payload = BytesIO(data)
        client.put_object(
            _storage_bucket_name(),
            object_path,
            payload,
            length=len(data),
            content_type=content_type,
        )
    except Exception as exc:
        raise StorageUnavailableError("Failed to upload object to MinIO.") from exc


def store_object_stream(object_path: str, source: BinaryIO, size: int, content_type: str) -> None:
    if size <= 0:
        raise StorageUnavailableError("Invalid object size.")
    try:
        source.seek(0)
    except Exception:
        pass
    if _is_local_backend():
        destination = _resolve_local_path(object_path)
        destination.parent.mkdir(parents=True, exist_ok=True)
        with destination.open("wb") as handle:
            shutil.copyfileobj(source, handle)
        return
    try:
        client = _build_minio_client()
        client.put_object(
            _storage_bucket_name(),
            object_path,
            source,
            length=size,
            content_type=content_type,
        )
    except Exception as exc:
        raise StorageUnavailableError("Failed to upload object to MinIO.") from exc


def load_object_bytes(object_path: str) -> tuple[bytes, str]:
    if _is_local_backend():
        source = _resolve_local_path(object_path)
        if not source.exists():
            raise FileNotFoundError(object_path)
        # Upload endpoint only accepts image types. Return a generic image MIME fallback when missing.
        suffix = source.suffix.lower()
        media_type = {
            ".avif": "image/avif",
            ".gif": "image/gif",
            ".jpg": "image/jpeg",
            ".jpeg": "image/jpeg",
            ".png": "image/png",
            ".webp": "image/webp",
        }.get(suffix, "application/octet-stream")
        return source.read_bytes(), media_type
    try:
        client = _build_minio_client()
        response = client.get_object(_storage_bucket_name(), object_path)
        try:
            body = response.read()
            media_type = response.headers.get("Content-Type", "application/octet-stream")
            return body, media_type
        finally:
            response.close()
            response.release_conn()
    except S3Error as exc:
        if exc.code in {"NoSuchKey", "NoSuchObject", "NoSuchBucket"}:
            raise FileNotFoundError(object_path) from exc
        raise StorageUnavailableError("Failed to read object from MinIO.") from exc
    except Exception as exc:
        raise StorageUnavailableError("Failed to read object from MinIO.") from exc
