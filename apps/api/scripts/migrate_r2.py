"""Copy one S3 bucket without deleting or overwriting objects.

Provide SOURCE_ENDPOINT, SOURCE_ACCESS_KEY_ID, SOURCE_SECRET_ACCESS_KEY,
SOURCE_BUCKET_NAME and R2_ENDPOINT, R2_ACCESS_KEY_ID, R2_SECRET_ACCESS_KEY,
R2_BUCKET_NAME in the environment. Default is inventory only; --copy writes.
Run with writers paused for a final verified cutover. Keep source intact.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from tempfile import TemporaryFile
from urllib.parse import urlparse

from minio import Minio
from minio.error import S3Error


def client(prefix: str) -> Minio:
    endpoint = urlparse(os.environ[f"{prefix}_ENDPOINT"])
    if endpoint.scheme not in {"http", "https"} or not endpoint.netloc:
        raise ValueError("Endpoint must be an HTTP(S) origin")
    return Minio(
        endpoint.netloc,
        access_key=os.environ[f"{prefix}_ACCESS_KEY_ID"],
        secret_key=os.environ[f"{prefix}_SECRET_ACCESS_KEY"],
        secure=endpoint.scheme == "https",
        region="auto" if prefix == "R2" else None,
    )


def inventory(storage: Minio, bucket: str) -> dict:
    return {
        obj.object_name: (obj.size, obj.etag, str(obj.last_modified))
        for obj in storage.list_objects(bucket, recursive=True)
    }


def digest(storage: Minio, bucket: str, key: str, output=None) -> tuple[str, int]:
    response = storage.get_object(bucket, key)
    checksum = hashlib.sha256()
    size = 0
    try:
        for chunk in response.stream(1024 * 1024):
            checksum.update(chunk)
            size += len(chunk)
            if output is not None:
                output.write(chunk)
    finally:
        response.close()
        response.release_conn()
    return checksum.hexdigest(), size


def migrate(source: Minio, target: Minio, source_bucket: str, target_bucket: str,
            copy: bool = False) -> dict:
    before = inventory(source, source_bucket)
    report = {"source_objects": len(before),
              "source_bytes": sum(value[0] or 0 for value in before.values()),
              "copied": 0, "verified": 0, "complete": False}
    if not copy:
        return report
    for key, (size, _, _) in before.items():
        with TemporaryFile() as spool:
            original = source.stat_object(source_bucket, key)
            expected = digest(source, source_bucket, key, spool)
            if expected[1] != size:
                raise RuntimeError("Source changed during copy; cutover forbidden")
            try:
                target.stat_object(target_bucket, key)
            except S3Error as exc:
                if exc.code not in {"NoSuchKey", "NoSuchObject", "NotFound"}:
                    raise
                spool.seek(0)
                target.put_object(target_bucket, key, spool, size,
                                  content_type=original.content_type or "application/octet-stream",
                                  metadata=original.metadata)
                report["copied"] += 1
            if digest(target, target_bucket, key) != expected:
                raise RuntimeError("Destination conflict/checksum mismatch; no overwrite performed")
            report["verified"] += 1
    if inventory(source, source_bucket) != before:
        raise RuntimeError("Source inventory changed; pause writers and repeat before cutover")
    if not before:
        raise RuntimeError("Empty source requires manual confirmation; cutover forbidden")
    report["complete"] = True
    return report


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--copy", action="store_true")
    args = parser.parse_args()
    try:
        report = migrate(client("SOURCE"), client("R2"),
                         os.environ["SOURCE_BUCKET_NAME"], os.environ["R2_BUCKET_NAME"], args.copy)
    except Exception as exc:
        # SDK errors may contain signed URLs or private object names.
        print(json.dumps({"complete": False, "error_type": type(exc).__name__}))
        raise SystemExit(1) from None
    print(json.dumps(report))


if __name__ == "__main__":
    main()
