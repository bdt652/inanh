"""Offline coverage for explicit R2 selection and existing storage behavior."""

import asyncio
from io import BytesIO
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from fastapi import HTTPException
from pydantic import ValidationError

from app.api.v1 import uploads
from app.api.v1.schemas import UploadBatchCompleteRequest, UploadPresignRequest
from app.core import storage
from app.core.config import Settings


@pytest.fixture
def config(monkeypatch):
    configured = SimpleNamespace(
        storage_backend="r2",
        r2_endpoint="https://test-account.r2.cloudflarestorage.com",
        r2_bucket_name="r2-test-bucket",
        r2_access_key_id="dummy-r2-access",
        r2_secret_access_key="dummy-r2-secret",
        minio_endpoint="http://minio:9000",
        minio_bucket_name="legacy-bucket",
        minio_root_user="dummy-minio-access",
        minio_root_password="dummy-minio-secret",
        minio_secure=False,
        minio_public_base_url="https://media.example.com",
        upload_max_files=10,
        upload_max_bytes=1000,
    )
    monkeypatch.setattr(storage, "settings", configured)
    monkeypatch.setattr(uploads, "settings", configured)
    # Never permit an accidentally unmocked SDK connection.
    monkeypatch.setattr(storage, "Minio", Mock())
    return configured


def test_settings_accept_explicit_r2_and_preserve_default():
    values = dict(_env_file=None, admin_token_secret="test-only")
    configured = Settings(**values, storage_backend=" R2 ", r2_endpoint="https://example.com",
                          r2_bucket_name="homelab", r2_access_key_id="dummy", r2_secret_access_key="dummy")
    assert configured.storage_backend == "r2"
    assert configured.r2_bucket_name == "homelab"
    assert configured.r2_endpoint == "https://example.com"
    assert configured.r2_access_key_id == configured.r2_secret_access_key == "dummy"
    assert Settings(**values).storage_backend == "minio"
    with pytest.raises(ValidationError):
        Settings(**values, storage_backend="unknown")


def test_r2_client_uses_auto_region_and_dedicated_credentials(config):
    storage._build_minio_client()
    storage.Minio.assert_called_once_with(
        "test-account.r2.cloudflarestorage.com", access_key="dummy-r2-access",
        secret_key="dummy-r2-secret", secure=True, region="auto",
    )


def test_real_sdk_r2_presign_is_offline_and_signs_api_host(config, monkeypatch):
    from urllib.parse import parse_qs, urlparse

    from minio import Minio
    from urllib3 import PoolManager

    monkeypatch.setattr(storage, "Minio", Minio)
    request = Mock(side_effect=AssertionError("Network access is forbidden in this test"))
    monkeypatch.setattr(PoolManager, "urlopen", request)
    client = storage._build_minio_client()
    signed = client.presigned_put_object(config.r2_bucket_name, "photo.jpg")
    parsed = urlparse(signed)
    assert parsed.hostname == "test-account.r2.cloudflarestorage.com"
    assert parsed.path == "/r2-test-bucket/photo.jpg"
    assert "/auto/s3/aws4_request" in parse_qs(parsed.query)["X-Amz-Credential"][0]
    assert uploads._public_presigned_url(signed) == signed
    request.assert_not_called()


@pytest.mark.parametrize("field", ["r2_endpoint", "r2_bucket_name", "r2_access_key_id", "r2_secret_access_key"])
def test_r2_missing_configuration_fails_without_sdk(config, field):
    setattr(config, field, "")
    with pytest.raises(storage.StorageUnavailableError):
        storage._build_minio_client()
    storage.Minio.assert_not_called()


@pytest.mark.parametrize("endpoint", ["http://example.com", "https://example.com/bucket", "https://example.com?x=1"])
def test_r2_rejects_invalid_endpoints(config, endpoint):
    config.r2_endpoint = endpoint
    with pytest.raises(storage.StorageUnavailableError):
        storage._build_minio_client()
    storage.Minio.assert_not_called()


def test_minio_client_unchanged(config):
    config.storage_backend = "minio"
    storage._build_minio_client()
    storage.Minio.assert_called_once_with(
        "minio:9000", access_key="dummy-minio-access", secret_key="dummy-minio-secret", secure=False,
    )


@pytest.mark.parametrize("backend,bucket", [("r2", "r2-test-bucket"), ("minio", "legacy-bucket")])
def test_readiness_never_creates_or_sets_policy_on_r2(config, backend, bucket):
    config.storage_backend = backend
    client = storage.Minio.return_value
    client.bucket_exists.return_value = False
    if backend == "r2":
        with pytest.raises(storage.StorageUnavailableError):
            storage.ensure_storage_ready()
        client.make_bucket.assert_not_called()
        client.set_bucket_policy.assert_not_called()
        client.bucket_exists.return_value = True
        storage.ensure_storage_ready()
        client.make_bucket.assert_not_called()
        client.set_bucket_policy.assert_not_called()
    else:
        storage.ensure_storage_ready()
        client.make_bucket.assert_called_once_with(bucket)
        assert client.set_bucket_policy.call_args.args[0] == bucket
    client.bucket_exists.assert_called_with(bucket)


@pytest.mark.parametrize("backend,bucket", [("r2", "r2-test-bucket"), ("minio", "legacy-bucket")])
def test_object_operations_use_selected_bucket(config, backend, bucket):
    config.storage_backend = backend
    client = storage.Minio.return_value
    storage.store_object_bytes("image.jpg", b"image", "image/jpeg")
    assert client.put_object.call_args.args[:2] == (bucket, "image.jpg")
    storage.store_object_stream("stream.jpg", BytesIO(b"image"), 5, "image/jpeg")
    assert client.put_object.call_args.args[:2] == (bucket, "stream.jpg")
    response = client.get_object.return_value
    response.read.return_value = b"image"
    response.headers = {"Content-Type": "image/jpeg"}
    assert storage.load_object_bytes("image.jpg") == (b"image", "image/jpeg")
    client.get_object.assert_called_once_with(bucket, "image.jpg")
    response.close.assert_called_once()
    response.release_conn.assert_called_once()
    monkey_client = Mock(return_value=client)
    # uploads imports the compatibility builder directly.
    with pytest.MonkeyPatch.context() as patcher:
        patcher.setattr(uploads, "_build_minio_client", monkey_client)
        uploads._remove_object_key("image.jpg")
    client.remove_object.assert_called_once_with(bucket, "image.jpg")


def session_db(**overrides):
    session = dict(status="open", counts={}, max_files=10, max_bytes=1000)
    session.update(overrides)
    collection = SimpleNamespace(find_one=AsyncMock(return_value=session), update_one=AsyncMock())
    return {"upload_sessions": collection}


@pytest.mark.parametrize("backend,bucket", [("r2", "r2-test-bucket"), ("minio", "legacy-bucket")])
def test_presign_selects_bucket_and_only_rewrites_minio(config, monkeypatch, backend, bucket):
    config.storage_backend = backend
    client = Mock()
    raw = "https://test-account.r2.cloudflarestorage.com/r2-test-bucket/key?signature=keep"
    client.presigned_put_object.return_value = raw
    monkeypatch.setattr(uploads, "_build_minio_client", lambda: client)
    payload = UploadPresignRequest(files=[dict(filename="photo.jpg", size=5, content_type="image/jpeg")])
    result = asyncio.run(uploads.presign_uploads("session", payload, {"id": "user"}, session_db()))
    assert client.presigned_put_object.call_args.args[0] == bucket
    if backend == "r2":
        assert result[0].url == raw
        assert uploads._public_presigned_url(raw) == raw
    else:
        assert result[0].url.startswith("https://media.example.com/")
        assert result[0].url.endswith("?signature=keep")


@pytest.mark.parametrize("overrides,sample", [({}, b"\xff\xd8\xffjpeg"), ({}, b"not-image"),
                                                   ({"max_files": 1, "counts": {"total_keys": 1}}, b""),
                                                   ({"max_bytes": 1}, b"")])
def test_r2_batch_stat_get_and_rejection_delete_use_r2(config, monkeypatch, overrides, sample):
    client = Mock()
    client.stat_object.return_value.size = 7
    client.get_object.return_value.read.return_value = sample
    monkeypatch.setattr(uploads, "_build_minio_client", lambda: client)
    result = asyncio.run(uploads.complete_batch(
        "session", UploadBatchCompleteRequest(keys=["image.jpg"]), {"id": "user"}, session_db(**overrides),
    ))
    client.stat_object.assert_called_once_with("r2-test-bucket", "image.jpg")
    if overrides:
        client.get_object.assert_not_called()
    else:
        client.get_object.assert_called_once_with("r2-test-bucket", "image.jpg", offset=0, length=262144)
        client.get_object.return_value.close.assert_called_once()
        client.get_object.return_value.release_conn.assert_called_once()
    if overrides or sample == b"not-image":
        assert result.rejected == 1
        client.remove_object.assert_called_once_with("r2-test-bucket", "image.jpg")
    else:
        assert result.valid_images == 1
        client.remove_object.assert_not_called()


def test_local_operations_do_not_build_s3_client(config, monkeypatch, tmp_path):
    config.storage_backend = "local"
    monkeypatch.setattr(storage, "ensure_uploads_dir", lambda: tmp_path)
    storage.ensure_storage_ready()
    storage.store_object_bytes("image.jpg", b"image", "image/jpeg")
    assert storage.load_object_bytes("image.jpg") == (b"image", "image/jpeg")
    storage.store_object_stream("stream.jpg", BytesIO(b"image"), 5, "image/jpeg")
    monkeypatch.setattr(uploads, "ensure_uploads_dir", lambda: tmp_path)
    uploads._remove_object_key("image.jpg")
    assert not (tmp_path / "image.jpg").exists()
    with pytest.raises(HTTPException) as exc:
        asyncio.run(uploads.presign_uploads(
            "session", UploadPresignRequest(files=[dict(filename="image.jpg", size=5)]),
            {"id": "user"}, session_db(),
        ))
    assert exc.value.status_code == 503
    storage.Minio.assert_not_called()
