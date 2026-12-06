from __future__ import annotations

import os
from pathlib import Path, PurePosixPath

from app.config.settings import get_settings
from app.storage.base import ObjectStorage


def _safe_key(key: str) -> str:
    value = str(PurePosixPath(key))
    if value.startswith("/") or ".." in PurePosixPath(value).parts:
        raise ValueError("invalid object key")
    return value


class LocalObjectStorage(ObjectStorage):
    def __init__(self, root: str) -> None:
        self.root = Path(root).resolve()
        self.root.mkdir(parents=True, exist_ok=True)

    def _path(self, key: str) -> Path:
        return self.root.joinpath(*PurePosixPath(_safe_key(key)).parts)

    def put(self, key: str, data: bytes, content_type: str | None = None) -> None:
        path = self._path(key)
        path.parent.mkdir(parents=True, exist_ok=True)
        temporary = path.with_suffix(path.suffix + ".tmp")
        temporary.write_bytes(data)
        os.replace(temporary, path)

    def get(self, key: str) -> bytes:
        return self._path(key).read_bytes()

    def delete(self, key: str) -> None:
        self._path(key).unlink(missing_ok=True)

    def healthcheck(self) -> bool:
        return self.root.exists() and os.access(self.root, os.W_OK)


class S3ObjectStorage(ObjectStorage):
    def __init__(self) -> None:
        settings = get_settings()
        try:
            import boto3
        except ImportError as exc:
            raise RuntimeError("boto3 is required for S3 object storage") from exc
        self.bucket = settings.object_storage_bucket
        self.client = boto3.client(
            "s3", endpoint_url=settings.object_storage_endpoint_url,
            aws_access_key_id=settings.object_storage_access_key,
            aws_secret_access_key=settings.object_storage_secret_key,
            region_name=settings.object_storage_region,
        )

    def put(self, key: str, data: bytes, content_type: str | None = None) -> None:
        kwargs = {"Bucket": self.bucket, "Key": _safe_key(key), "Body": data}
        if content_type:
            kwargs["ContentType"] = content_type
        self.client.put_object(**kwargs)

    def get(self, key: str) -> bytes:
        return self.client.get_object(Bucket=self.bucket, Key=_safe_key(key))["Body"].read()

    def delete(self, key: str) -> None:
        self.client.delete_object(Bucket=self.bucket, Key=_safe_key(key))

    def healthcheck(self) -> bool:
        self.client.head_bucket(Bucket=self.bucket)
        return True


def get_object_storage() -> ObjectStorage:
    settings = get_settings()
    if settings.object_storage_backend == "s3":
        return S3ObjectStorage()
    return LocalObjectStorage(settings.object_storage_local_path)
