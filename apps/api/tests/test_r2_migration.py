"""Deterministic migration safety tests; never use live services."""
from io import BytesIO
from types import SimpleNamespace

import pytest
from minio.error import S3Error
from starlette.requests import Request

from scripts.migrate_r2 import migrate
from app.core.config import settings
from app.core.uploads import build_object_url, build_public_upload_url


class Response(BytesIO):
    def stream(self, size):
        while chunk := self.read(size):
            yield chunk

    def release_conn(self):
        pass


class Bucket:
    def __init__(self, objects):
        self.objects = dict(objects)
        self.writes = []

    def list_objects(self, bucket, recursive):
        return [SimpleNamespace(object_name=k, size=len(v), etag=v.hex(), last_modified="fixed")
                for k, v in self.objects.items()]

    def get_object(self, bucket, key):
        return Response(self.objects[key])

    def stat_object(self, bucket, key):
        if key not in self.objects:
            raise S3Error(response=None, code="NoSuchKey", message="missing", resource=key,
                          request_id="request", host_id="host")
        return SimpleNamespace(content_type="image/jpeg", metadata={})

    def put_object(self, bucket, key, data, size, **kwargs):
        self.writes.append(key)
        self.objects[key] = data.read(size)


def test_inventory_is_read_only():
    source, target = Bucket({"photo": b"image"}), Bucket({})
    report = migrate(source, target, "source", "target")
    assert report["source_objects"] == 1
    assert not report["complete"]
    assert not target.writes


def test_copy_verifies_and_is_resumable_without_overwrites():
    source, target = Bucket({"photo": b"image", "empty": b""}), Bucket({})
    first = migrate(source, target, "source", "target", True)
    assert first["complete"] and first["copied"] == first["verified"] == 2
    second = migrate(source, target, "source", "target", True)
    assert second["complete"] and second["copied"] == 0 and second["verified"] == 2
    assert source.objects == target.objects


def test_conflicting_destination_is_not_overwritten():
    source, target = Bucket({"photo": b"original"}), Bucket({"photo": b"other"})
    with pytest.raises(RuntimeError, match="conflict"):
        migrate(source, target, "source", "target", True)
    assert not target.writes
    assert target.objects["photo"] == b"other"


def test_source_changes_forbid_cutover():
    source, target = Bucket({"photo": b"image"}), Bucket({})
    initial = source.list_objects
    calls = 0

    def changing(*args, **kwargs):
        nonlocal calls
        calls += 1
        if calls > 1:
            source.objects["late"] = b"new"
        return initial(*args, **kwargs)

    source.list_objects = changing
    with pytest.raises(RuntimeError, match="inventory changed"):
        migrate(source, target, "source", "target", True)


def test_empty_source_cannot_authorize_cutover():
    with pytest.raises(RuntimeError, match="Empty source"):
        migrate(Bucket({}), Bucket({}), "source", "target", True)


@pytest.mark.parametrize("base", ["https://inanh24h.com/media", None])
def test_r2_generated_urls_do_not_use_minio(monkeypatch, base):
    monkeypatch.setattr(settings, "storage_backend", "r2")
    monkeypatch.setattr(settings, "media_public_base_url", base)
    monkeypatch.setattr(settings, "minio_public_base_url", "https://legacy.example/bucket")
    request = Request({"type": "http", "scheme": "https", "server": ("api.example", 443),
                       "path": "/", "headers": [(b"host", b"api.example")]})
    object_url = build_object_url("products/a.jpg")
    request_url = build_public_upload_url(request, "products/a.jpg")
    assert "legacy.example" not in object_url + request_url
    if base:
        assert object_url == request_url == base + "/products/a.jpg"
    else:
        assert object_url == "/uploads/products/a.jpg"
        assert request_url == "https://api.example/uploads/products/a.jpg"
